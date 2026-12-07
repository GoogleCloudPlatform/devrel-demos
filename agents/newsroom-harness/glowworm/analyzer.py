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
"""Deterministic Markdown analyzer and style linter for Glowworm Newsroom."""

from dataclasses import asdict, dataclass, field
import re
import statistics
from typing import Any, Dict, List, Optional, Tuple

from .cuts import (
    CutLedger,
    EffectiveProfileResult,
    EvaluationReport,
    evaluate_ledger,
    resolve_effective_profile,
)
from .office_rules import (
    OfficeRulesRegistry,
    apply_office_profile_overrides,
    load_office_rules,
)
from .profiles import VoiceProfile, resolve_voice_profile
from .scoring import LintIssue, TrustScore, compute_trust_score
from .trust import run_trust_checks
from .rules import (
    BORING_SUBHEADING_PATTERNS,
    CANNED_CLOSING_HEADING_PATTERNS,
    CANNED_CLOSING_HEADINGS,
    COLLECTIVE_AUTHORITY_RE,
    COMMITMENT_CLOSING_TERMS,
    CORPORATE_AI_SLOP_PHRASES,
    DIMINISHING_STEREOTYPE_PATTERNS,
    EMOJI_RE,
    ENTERPRISE_PRONOUN_RE,
    ENTERPRISE_TRUST_PILLAR_TERMS,
    FIRST_PERSON_SINGULAR_RE,
    INFORMAL_SLANG_PATTERNS,
    RAW_ACADEMIC_JARGON_PATTERNS,
    WEAK_HEDGE_PHRASES,
    WORDY_FILLER_PATTERNS,
)

WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(\[])")
QUOTED_SPAN_RE = re.compile(r'(?:"[^"]*"|“[^”]*”)')
NUMERIC_PROOF_RE = re.compile(r"\b\d+(?:[.,]\d+)*(?:%|x|X|\+|k|K|M|B|T)?\b")
BOLD_LEAD_RE = re.compile(r"^\s*\*\*[^*]+\*\*")


@dataclass
class DocumentMetrics:
    voice_profile: str
    executive_weight: float
    technical_weight: float
    total_words: int
    total_sentences: int
    total_paragraphs: int
    total_bullets: int
    total_headings: int
    bullet_block_ratio: float
    bold_lead_bullet_ratio: float
    single_sentence_para_ratio: float
    avg_para_words: float
    max_para_words: int
    avg_sentence_words: float
    sentence_length_cv: float
    fk_grade: float
    enterprise_pronouns_per_1k: float
    numbers_per_1k: float
    trust_pillar_hits: int
    has_commitment_closing: bool


@dataclass
class AnalysisResult:
    passed: bool
    metrics: DocumentMetrics
    issues: List[LintIssue] = field(default_factory=list)
    trust_score: TrustScore = field(default_factory=lambda: compute_trust_score([]))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "metrics": asdict(self.metrics),
            "trust_score": self.trust_score.to_dict(),
            "issues": [asdict(i) for i in self.issues],
        }


def _count_syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 1
    if len(w) <= 3:
        return 1
    vowels = re.findall(r"[aeiouy]+", w)
    count = len(vowels)
    if w.endswith("e") and not w.endswith("le"):
        count -= 1
    elif w.endswith(("es", "ed")) and len(vowels) > 1:
        count -= 1
    return max(1, count)


def _strip_quoted_spans(text: str) -> str:
    """Remove double-quoted customer/executive quote spans so quoted 'I' or '!' are not flagged."""
    return QUOTED_SPAN_RE.sub(" ", text)


def _strip_markdown_formatting(text: str) -> str:
    """Strip inline markdown links/emphasis while keeping readable words."""
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*_`~]", "", s)
    return s.strip()


_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?$")
_HR_LINE_RE = re.compile(r"^([-*_])(?:\s*\1){2,}$")


def _parse_markdown_blocks(text: str) -> Tuple[List[Tuple[int, str, str, str]], List[int]]:
    """
    Parse markdown into blocks outside fenced code blocks.
    Returns:
      - blocks: list of (start_line, kind, raw_text, clean_text)
        where kind in {"heading", "bullet", "paragraph"}
      - table_lines: list of line numbers containing markdown table rows
    """
    lines = text.splitlines()
    in_code_block = False
    blocks: List[Tuple[int, str, str, str]] = []
    table_lines: List[int] = []

    curr_lines: List[str] = []
    curr_start = 1
    curr_kind: Optional[str] = None

    def flush() -> None:
        nonlocal curr_lines, curr_kind
        if not curr_lines or not curr_kind:
            curr_lines = []
            curr_kind = None
            return
        raw = " ".join(x.strip() for x in curr_lines).strip()
        clean = _strip_markdown_formatting(raw)
        if clean:
            blocks.append((curr_start, curr_kind, raw, clean))
        curr_lines = []
        curr_kind = None

    n = len(lines)
    i = 0
    while i < n:
        idx = i + 1
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            in_code_block = not in_code_block
            i += 1
            continue
        if in_code_block:
            i += 1
            continue

        if not stripped:
            flush()
            i += 1
            continue

        # Ignore horizontal rules (including spaced thematic breaks like '- - -') or pure image lines
        if _HR_LINE_RE.match(stripped) or re.match(r"^!\[[^\]]*\]\([^)]*\)$", stripped):
            flush()
            i += 1
            continue

        # Detect markdown tables (aligned with export_gdocs.py: header + separator + contiguous rows,
        # including GFM tables without outer pipes). Require '|' in the separator so bare '---' HRs
        # or Setext headings after a line containing '|' are never misclassified as tables.
        next_stripped = lines[i + 1].strip() if i + 1 < n else ""
        if (
            "|" in stripped
            and i + 1 < n
            and "|" in next_stripped
            and _TABLE_SEP_RE.match(next_stripped)
        ):
            flush()
            table_lines.append(idx)
            table_lines.append(idx + 1)
            i += 2
            while i < n:
                row_s = lines[i].strip()
                if not row_s or "|" not in row_s or _HR_LINE_RE.match(row_s):
                    break
                table_lines.append(i + 1)
                i += 1
            continue

        # Legacy fallback: standalone outer-pipe row without separator
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            flush()
            table_lines.append(idx)
            i += 1
            continue

        # Detect headings
        heading_match = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading_match:
            flush()
            h_raw = heading_match.group(2).strip()
            h_clean = _strip_markdown_formatting(h_raw)
            if h_clean:
                blocks.append((idx, "heading", h_raw, h_clean))
            i += 1
            continue

        # Detect bullet / numbered list items (including CommonMark lone-marker bullets followed by next-line text)
        bullet_match = re.match(r"^(?:[*+-]|\d+\.)(?:\s+(.*))?$", stripped)
        if bullet_match:
            flush()
            curr_start = idx
            curr_kind = "bullet"
            body = (bullet_match.group(1) or "").strip()
            curr_lines = [body] if body else []
            i += 1
            continue

        # Continuation or start of paragraph/bullet:
        # Bullet continuations require indentation (matching export_gdocs.py), except for the
        # first content line immediately after a CommonMark lone-marker bullet (`-`, `*`, `1.`).
        if curr_kind == "paragraph" or (
            curr_kind == "bullet"
            and (not curr_lines or line.startswith(("  ", "\t")))
        ):
            curr_lines.append(stripped)
        else:
            flush()
            curr_start = idx
            curr_kind = "paragraph"
            curr_lines = [stripped]
        i += 1

    flush()
    return blocks, table_lines


def analyze_markdown(
    text: str,
    mode: str = "work",
    voice: str = "executive",
    executive_weight: Optional[float] = None,
    technical_weight: Optional[float] = None,
    mix: Optional[Dict[str, str]] = None,
    *,
    ledger: Optional[CutLedger] = None,
    reference_texts: Optional[Dict[str, str]] = None,
    office_rules: Optional[OfficeRulesRegistry] = None,
    use_default_office_rules: bool = True,
) -> AnalysisResult:
    """Analyze a Markdown draft against the resolved Glowworm VoiceProfile, office rules, and Trust checks."""
    eval_report: Optional[EvaluationReport] = None
    effective_profile: Optional[EffectiveProfileResult] = None
    ledger_delta_fields: set[str] = set()
    if ledger is not None:
        eval_report = evaluate_ledger(ledger)
        effective_profile = resolve_effective_profile(ledger, report=eval_report)
        profile: VoiceProfile = effective_profile.profile
        leaf_by_id = {leaf.id: leaf for leaf in ledger.leaves}
        for cid in effective_profile.applied_delta_ids:
            leaf = leaf_by_id.get(cid)
            if leaf is not None and isinstance(leaf.payload.get("field"), str):
                ledger_delta_fields.add(leaf.payload["field"])
    else:
        profile = resolve_voice_profile(
            voice=voice,
            executive_weight=executive_weight,
            technical_weight=technical_weight,
            mix=mix,
        )

    active_office_rules: Optional[OfficeRulesRegistry] = office_rules
    if active_office_rules is None and use_default_office_rules:
        active_office_rules = load_office_rules()
    if active_office_rules is not None:
        profile = apply_office_profile_overrides(
            profile,
            active_office_rules,
            skip_fields=ledger_delta_fields,
        )

    issues: List[LintIssue] = []

    blocks, table_lines = _parse_markdown_blocks(text)

    if table_lines and not profile.allow_markdown_tables:
        issues.append(
            LintIssue(
                code="MARKDOWN_TABLE_NOT_ALLOWED",
                severity="error",
                line=table_lines[0],
                message=(
                    "Flagship executive articles prefer flowing prose and concise lists "
                    "rather than Markdown tables. Convert tables into tight paragraphs or varied-lead bullets "
                    "('**Intro.** Deep dive...' or 'Intro. Deep dive...')."
                ),
            )
        )

    headings = [b for b in blocks if b[1] == "heading"]
    paragraphs = [b for b in blocks if b[1] == "paragraph"]
    bullets = [b for b in blocks if b[1] == "bullet"]
    body_blocks = [b for b in blocks if b[1] in ("paragraph", "bullet")]

    # Check headings
    for line_no, _, raw_h, clean_h in headings:
        low_h = clean_h.lower().strip()
        for pat in BORING_SUBHEADING_PATTERNS:
            if re.match(pat, low_h):
                issues.append(
                    LintIssue(
                        code="BORING_SUBHEADING",
                        severity="error",
                        line=line_no,
                        excerpt=raw_h,
                        message=(
                            f"Generic academic subheading '{clean_h}'. Use an outcome-oriented executive "
                            "subheading (e.g., 'Accelerating mission impact across key workflows')."
                        ),
                    )
                )
                break

        normalized_h = " ".join(re.sub(r"[^\w\s]", " ", low_h.replace("’", "'")).split())
        if normalized_h in CANNED_CLOSING_HEADINGS or any(
            re.search(pat, normalized_h) for pat in CANNED_CLOSING_HEADING_PATTERNS
        ):
            issues.append(
                LintIssue(
                    code="CANNED_CLOSING_HEADING",
                    severity="error",
                    line=line_no,
                    excerpt=raw_h,
                    message=(
                        f"Formulaic commitment closing heading '{clean_h}'. Avoid 'What we commit to...' / "
                        "'Our commitments to...' boilerplate; pick a varied Beat 7 outro that fits the article "
                        "(e.g., 'Get started today', 'Putting this into practice', 'Looking ahead', "
                        "'The takeaway for engineering leaders', 'Explore the open stack', or a clean narrative "
                        "callback with no closing heading)."
                    ),
                )
            )

    total_words = 0
    total_syllables = 0
    total_sentences = 0
    para_word_counts: List[int] = []
    sentence_word_counts: List[int] = []
    single_sentence_paras = 0
    bold_lead_bullets = 0
    enterprise_pronoun_hits = 0
    collective_pronoun_hits = 0
    numeric_proof_hits = 0

    for line_no, kind, raw_b, clean_b in body_blocks:
        words = WORD_RE.findall(clean_b)
        w_count = len(words)
        total_words += w_count
        total_syllables += sum(_count_syllables(w) for w in words)

        sents = [s for s in SENTENCE_SPLIT_RE.split(clean_b) if s.strip()]
        s_count = max(1, len(sents)) if w_count > 0 else 0
        total_sentences += s_count
        for sent in sents:
            sent_words = WORD_RE.findall(sent)
            if sent_words:
                sentence_word_counts.append(len(sent_words))
            if len(sent_words) > profile.max_sentence_words:
                issues.append(
                    LintIssue(
                        code="LONG_SENTENCE",
                        severity="warning",
                        line=line_no,
                        excerpt=sent[:80] + ("..." if len(sent) > 80 else ""),
                        message=(
                            f"Sentence is {len(sent_words)} words (max recommended: {profile.max_sentence_words} words). "
                            "Split multi-clause sentences for crisp, scannable prose."
                        ),
                    )
                )

        if kind == "paragraph":
            para_word_counts.append(w_count)
            if s_count == 1:
                single_sentence_paras += 1
            if w_count > profile.max_para_words:
                issues.append(
                    LintIssue(
                        code="WALL_OF_TEXT",
                        severity="error",
                        line=line_no,
                        excerpt=clean_b[:90] + ("..." if len(clean_b) > 90 else ""),
                        message=(
                            f"Paragraph is {w_count} words (max allowed: {profile.max_para_words}). "
                            "Break long blocks into crisp 2-3 sentence paragraphs or a concise bullet list."
                        ),
                    )
                )
        elif kind == "bullet":
            if BOLD_LEAD_RE.match(raw_b) or (":" in raw_b[:65] and "**" in raw_b[:70]):
                bold_lead_bullets += 1

        enterprise_pronoun_hits += len(ENTERPRISE_PRONOUN_RE.findall(clean_b))
        collective_pronoun_hits += len(COLLECTIVE_AUTHORITY_RE.findall(clean_b))
        numeric_proof_hits += len(NUMERIC_PROOF_RE.findall(clean_b))

        low_b = clean_b.lower()

        # Strip quoted customer/partner/transcript spans before checking slang, diminishing language, first-person singular, and exclamation marks
        unquoted = _strip_quoted_spans(clean_b)

        # 1. Corporate AI Slop
        for phrase in CORPORATE_AI_SLOP_PHRASES:
            if re.search(rf"\b{re.escape(phrase)}\b", low_b):
                issues.append(
                    LintIssue(
                        code="CORPORATE_AI_SLOP",
                        severity="error",
                        line=line_no,
                        excerpt=phrase,
                        message=f"Avoid generic AI/corporate cliché '{phrase}'. State the concrete capability or outcome.",
                    )
                )

        # 2. Informal Slang / Substack Snark (outside direct quotes)
        for pat, label in INFORMAL_SLANG_PATTERNS:
            if re.search(pat, unquoted, flags=re.IGNORECASE):
                issues.append(
                    LintIssue(
                        code="INFORMAL_SLANG_OR_SNARK",
                        severity="error",
                        line=line_no,
                        excerpt=label,
                        message=(
                            f"Informal slang or colloquialism '{label}' breaks executive authority. "
                            "Replace with direct, architectural enterprise prose."
                        ),
                    )
                )

        # 3. Diminishing / Stereotyped Language (outside direct quotes)
        for pat, label in DIMINISHING_STEREOTYPE_PATTERNS:
            if re.search(pat, unquoted, flags=re.IGNORECASE):
                issues.append(
                    LintIssue(
                        code="DIMINISHING_LANGUAGE",
                        severity="error",
                        line=line_no,
                        excerpt=label,
                        message=(
                            f"Diminishing or stereotyped phrase '{label}' is prohibited. "
                            "Use rigorous, professional terminology."
                        ),
                    )
                )

        # 4. Weak Hedging
        for hedge in WEAK_HEDGE_PHRASES:
            if hedge in low_b:
                issues.append(
                    LintIssue(
                        code="WEAK_HEDGE",
                        severity="error",
                        line=line_no,
                        excerpt=hedge,
                        message=f"Weak hedge '{hedge}'. Flagship executive prose requires direct clarity.",
                    )
                )

        # 5. Raw Academic Jargon
        for pat, label in RAW_ACADEMIC_JARGON_PATTERNS:
            if re.search(pat, clean_b):
                issues.append(
                    LintIssue(
                        code="RAW_ACADEMIC_JARGON",
                        severity="error",
                        line=line_no,
                        excerpt=label,
                        message=(
                            f"Raw academic notation ({label}) detected. Translate statistical shorthand into "
                            "clear operational metrics for enterprise leaders."
                        ),
                    )
                )

        # 6. First-person singular outside quotes
        if not profile.allow_first_person_singular:
            fp_match = FIRST_PERSON_SINGULAR_RE.search(unquoted)
            if fp_match:
                issues.append(
                    LintIssue(
                        code="FIRST_PERSON_SINGULAR",
                        severity="error",
                        line=line_no,
                        excerpt=fp_match.group(0),
                        message=(
                            f"Unquoted first-person singular pronoun '{fp_match.group(0)}' found. "
                            "Flagship executive posts use a collective organizational voice ('we', 'our') "
                            "paired with direct customer address ('you', 'your')."
                        ),
                    )
                )

        # 7. Exclamation marks outside quotes
        if not profile.allow_exclamation_marks and "!" in unquoted:
            issues.append(
                LintIssue(
                    code="EXCLAMATION_MARK",
                    severity="error",
                    line=line_no,
                    excerpt="!",
                    message="Avoid exclamation marks in flagship executive prose.",
                )
            )

        # 8. Emojis
        if not profile.allow_emojis and EMOJI_RE.search(raw_b):
            issues.append(
                LintIssue(
                    code="EMOJI_NOT_ALLOWED",
                    severity="error",
                    line=line_no,
                    excerpt=EMOJI_RE.search(raw_b).group(0),
                    message="Emojis are not used in flagship executive articles.",
                )
            )

        # 9. Wordy filler phrasing (warning to encourage plain, concise wording)
        for pat, label in WORDY_FILLER_PATTERNS:
            if re.search(pat, unquoted, flags=re.IGNORECASE):
                issues.append(
                    LintIssue(
                        code="WORDY_PHRASE",
                        severity="warning",
                        line=line_no,
                        excerpt=label,
                        message=f"Wordy filler '{label}' bloats prose. Replace with direct wording.",
                    )
                )

    # Compute document-level ratios and metrics
    total_paragraphs = len(paragraphs)
    total_bullets = len(bullets)
    total_body_blocks = max(1, total_paragraphs + total_bullets)

    bullet_block_ratio = round(total_bullets / total_body_blocks, 3) if (total_paragraphs + total_bullets) > 0 else 0.0
    bold_lead_bullet_ratio = round(bold_lead_bullets / total_bullets, 3) if total_bullets > 0 else 0.0
    single_sentence_para_ratio = round(single_sentence_paras / total_paragraphs, 3) if total_paragraphs > 0 else 0.0

    avg_para_words = round(sum(para_word_counts) / total_paragraphs, 1) if total_paragraphs > 0 else 0.0
    max_para_words = max(para_word_counts) if para_word_counts else 0
    avg_sentence_words = round(total_words / total_sentences, 1) if total_sentences > 0 else 0.0
    if len(sentence_word_counts) >= 2:
        mean_sl = statistics.mean(sentence_word_counts)
        sentence_length_cv = round(statistics.stdev(sentence_word_counts) / mean_sl, 3) if mean_sl > 0 else 0.0
    else:
        sentence_length_cv = 0.0

    if total_words > 0 and total_sentences > 0:
        fk_grade = round(
            0.39 * (total_words / total_sentences) + 11.8 * (total_syllables / total_words) - 15.59,
            1,
        )
    else:
        fk_grade = 0.0

    scale_1k = (total_words / 1000.0) if total_words > 0 else 1.0
    enterprise_pronouns_per_1k = round(enterprise_pronoun_hits / scale_1k, 1) if total_words > 0 else 0.0
    numbers_per_1k = round(numeric_proof_hits / scale_1k, 1) if total_words > 0 else 0.0

    full_clean_lower = " ".join(b[3].lower() for b in body_blocks)
    trust_pillar_hits = sum(
        1 for term in ENTERPRISE_TRUST_PILLAR_TERMS if re.search(rf"\b{re.escape(term)}\b", full_clean_lower)
    )

    tail_blocks = blocks[-6:] if len(blocks) >= 6 else blocks
    tail_text_lower = " ".join(b[3].lower().replace("’", "'") for b in tail_blocks)
    has_final_paragraph_link = bool(
        blocks
        and blocks[-1][1] == "paragraph"
        and re.search(r"\[[^\]]+\]\(https?://[^)\s]+\)", blocks[-1][2])
    )
    has_commitment_closing = has_final_paragraph_link or any(
        re.search(rf"\b{re.escape(term)}\b", tail_text_lower) for term in COMMITMENT_CLOSING_TERMS
    )

    # Document-level checks (enforced when draft is at least 180 words)
    if total_words >= 180:
        if bullet_block_ratio < profile.min_bullet_block_ratio:
            issues.append(
                LintIssue(
                    code="LOW_STRUCTURED_BULLETS",
                    severity="error",
                    message=(
                        f"Structured bullet ratio is {bullet_block_ratio:.1%} (minimum required: "
                        f"{profile.min_bullet_block_ratio:.0%}). Include one concise, scannable bullet list "
                        f"({profile.min_bullet_block_ratio:.0%}-{profile.max_bullet_block_ratio:.0%} of body blocks "
                        "overall) while keeping most of the article in flowing prose."
                    ),
                )
            )

        if bullet_block_ratio > profile.max_bullet_block_ratio:
            issues.append(
                LintIssue(
                    code="BULLET_OVERUSE",
                    severity="warning",
                    message=(
                        f"Structured bullet ratio is {bullet_block_ratio:.1%} (maximum recommended: "
                        f"{profile.max_bullet_block_ratio:.0%}). Some bullets help scannability, but too many "
                        "read like an escaped slide deck—develop secondary lists in flowing prose paragraphs."
                    ),
                )
            )

        if total_bullets > 0 and bold_lead_bullet_ratio < profile.min_bold_lead_bullet_ratio:
            issues.append(
                LintIssue(
                    code="LOW_BOLD_LEAD_BULLETS",
                    severity="error",
                    message=(
                        f"Bold-lead bullet ratio is {bold_lead_bullet_ratio:.1%} (minimum required: "
                        f"{profile.min_bold_lead_bullet_ratio:.0%}). Use crisp lead-ins such as "
                        "'**Intro.** Deep dive...' or '**Company Name**, description...'."
                    ),
                )
            )

        if enterprise_pronouns_per_1k < profile.min_enterprise_pronouns_per_1k:
            issues.append(
                LintIssue(
                    code="LOW_ENTERPRISE_VOICE",
                    severity="error",
                    message=(
                        f"Enterprise pronoun density ('we/our/you/your') is {enterprise_pronouns_per_1k}/1k words "
                        f"(minimum required: {profile.min_enterprise_pronouns_per_1k}/1k). Address the reader "
                        "directly ('you', 'your') and speak with collective authority ('we', 'our')."
                    ),
                )
            )

        if numbers_per_1k < profile.min_numbers_per_1k:
            issues.append(
                LintIssue(
                    code="LOW_QUANTIFIED_PROOF",
                    severity="error",
                    message=(
                        f"Quantified proof density is {numbers_per_1k}/1k words (minimum required: "
                        f"{profile.min_numbers_per_1k}/1k). Include concrete scale metrics, percentages, "
                        "or before-and-after customer operational numbers."
                    ),
                )
            )

        if trust_pillar_hits < profile.min_trust_pillar_hits:
            issues.append(
                LintIssue(
                    code="MISSING_TRUST_GOVERNANCE_PILLAR",
                    severity="error",
                    message=(
                        f"Found only {trust_pillar_hits} relevant enterprise trust/governance/cost/ecosystem signal(s) "
                        f"(minimum required: {profile.min_trust_pillar_hits}). Cover the controls that matter "
                        "proportionally to this article's audience (for example, cost discipline, data ownership, "
                        "identity/permissions, or open ecosystem portability)."
                    ),
                )
            )

        if fk_grade < profile.min_fk_grade or fk_grade > profile.max_fk_grade:
            issues.append(
                LintIssue(
                    code="GRADE_OUT_OF_RANGE",
                    severity="error",
                    message=(
                        f"Flesch-Kincaid grade is {fk_grade} (target range: "
                        f"{profile.min_fk_grade}–{profile.max_fk_grade}). Adjust sentence length and vocabulary."
                    ),
                )
            )
        elif fk_grade > profile.ideal_max_fk_grade:
            issues.append(
                LintIssue(
                    code="READABILITY_ADVISORY",
                    severity="warning",
                    message=(
                        f"Flesch-Kincaid grade is {fk_grade} (ideal concise target: <= {profile.ideal_max_fk_grade}). "
                        "Simplify multi-clause sentences and swap heavy jargon for plain executive wording."
                    ),
                )
            )

        if avg_sentence_words > profile.max_avg_sentence_words:
            issues.append(
                LintIssue(
                    code="AVG_SENTENCE_TOO_LONG",
                    severity="error",
                    message=(
                        f"Average sentence length is {avg_sentence_words} words (max allowed: "
                        f"{profile.max_avg_sentence_words}). Shorten sentences for direct executive clarity."
                    ),
                )
            )

        if len(sentence_word_counts) >= 10 and sentence_length_cv < profile.min_sentence_length_cv:
            issues.append(
                LintIssue(
                    code="MONOTONOUS_RHYTHM",
                    severity="warning",
                    message=(
                        f"Sentence-length burstiness CV is {sentence_length_cv:.3f} "
                        f"(minimum recommended: {profile.min_sentence_length_cv:.2f}). "
                        "Vary sentence cadence by mixing short punchy claims with longer technical explanations."
                    ),
                )
            )

        if avg_para_words > profile.max_avg_para_words:
            issues.append(
                LintIssue(
                    code="AVG_PARA_TOO_LONG",
                    severity="error",
                    message=(
                        f"Average paragraph length is {avg_para_words} words (max allowed: "
                        f"{profile.max_avg_para_words}). Split dense narrative blocks into crisp 2-3 sentence paragraphs."
                    ),
                )
            )

        if total_words > profile.soft_max_words:
            issues.append(
                LintIssue(
                    code="VERBOSE_DRAFT",
                    severity="warning",
                    message=(
                        f"Draft is {total_words} words (concise target: <= {profile.soft_max_words} words). "
                        "Cut repeated points across sections and tighten padded clauses."
                    ),
                )
            )

        if collective_pronoun_hits < profile.min_collective_pronouns_count:
            issues.append(
                LintIssue(
                    code="LOW_COLLECTIVE_AUTHORITY",
                    severity="warning",
                    message=(
                        f"Found only {collective_pronoun_hits} collective organizational pronouns ('we/our/us'; "
                        f"recommended: >= {profile.min_collective_pronouns_count}). Pair 'you/your' with steady 'we/our' authority."
                    ),
                )
            )

        if profile.require_commitment_closing and not has_commitment_closing:
            issues.append(
                LintIssue(
                    code="MISSING_COMMITMENT_CLOSING",
                    severity="error",
                    message=(
                        "Missing Beat 7 closing section or next-step wrap-up in the final section "
                        "(choose an outro that fits the article: launch/get-started ramp, practical first steps, "
                        "looking ahead, executive takeaway, open-stack invitation, or a narrative callback with a direct resource link)."
                    ),
                )
            )

    issues.extend(
        run_trust_checks(
            raw_text=text,
            blocks=blocks,
            total_words=total_words,
            ledger=ledger,
            evaluation=eval_report,
            effective_profile=effective_profile,
            reference_texts=reference_texts,
            profile=profile,
            office_rules=active_office_rules,
        )
    )

    metrics = DocumentMetrics(
        voice_profile=profile.name,
        executive_weight=profile.executive_weight,
        technical_weight=profile.technical_weight,
        total_words=total_words,
        total_sentences=total_sentences,
        total_paragraphs=total_paragraphs,
        total_bullets=total_bullets,
        total_headings=len(headings),
        bullet_block_ratio=bullet_block_ratio,
        bold_lead_bullet_ratio=bold_lead_bullet_ratio,
        single_sentence_para_ratio=single_sentence_para_ratio,
        avg_para_words=avg_para_words,
        max_para_words=max_para_words,
        avg_sentence_words=avg_sentence_words,
        sentence_length_cv=sentence_length_cv,
        fk_grade=fk_grade,
        enterprise_pronouns_per_1k=enterprise_pronouns_per_1k,
        numbers_per_1k=numbers_per_1k,
        trust_pillar_hits=trust_pillar_hits,
        has_commitment_closing=has_commitment_closing,
    )

    trust_score = compute_trust_score(issues)
    passed = (not any(i.severity == "error" for i in issues)) and trust_score.passed
    return AnalysisResult(passed=passed, metrics=metrics, issues=issues, trust_score=trust_score)
