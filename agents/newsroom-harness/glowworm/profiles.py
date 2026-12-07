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
"""Voice profiles for Glowworm Newsroom (Flagship Executive vs. Technical Practitioner)."""

from dataclasses import dataclass, replace
from typing import Dict, Optional


@dataclass(frozen=True)
class VoiceProfile:
    name: str
    executive_weight: float
    technical_weight: float
    # Paragraph & sentence cadence
    max_para_words: int
    min_avg_para_words: float
    max_avg_para_words: float
    min_avg_sentence_words: float
    max_avg_sentence_words: float
    max_sentence_words: int
    soft_max_words: int
    ideal_max_fk_grade: float
    # Structured bullet & bold-lead targets (prose-majority balance: strategic bullets, no slide-deck bloat)
    min_bullet_block_ratio: float
    max_bullet_block_ratio: float
    min_bold_lead_bullet_ratio: float
    # Single-sentence bridge paragraph ratio
    min_single_sentence_para_ratio: float
    max_single_sentence_para_ratio: float
    # Voice & proof density (per 1,000 words)
    min_enterprise_pronouns_per_1k: float  # we, our, you, your
    min_collective_pronouns_count: int     # minimum we/our/us anchors
    min_numbers_per_1k: float
    min_trust_pillar_hits: int
    # Readability & rhythm bounds (Flesch-Kincaid Grade + sentence burstiness CV)
    min_fk_grade: float
    max_fk_grade: float
    min_sentence_length_cv: float
    # Structural & lexical switches
    allow_first_person_singular: bool
    allow_markdown_tables: bool
    allow_exclamation_marks: bool
    allow_emojis: bool
    require_commitment_closing: bool


# Flagship Executive Profile (Default)
# Calibrated against public enterprise keynote and launch posts (e.g., cloud.google.com/blog):
# - "Welcome to Gemini at Work 2026" (67.5% bullets, 36.7% bold-lead, 37.3w avg para, 22.6w avg sent)
# - "Introducing Gemini for government services" (60.5% bullets, 92.3% bold-lead, 33.8w avg para, 19.7w avg sent)
EXECUTIVE_PROFILE = VoiceProfile(
    name="executive",
    executive_weight=1.0,
    technical_weight=0.0,
    max_para_words=115,
    min_avg_para_words=22.0,
    max_avg_para_words=58.0,
    min_avg_sentence_words=14.0,
    max_avg_sentence_words=23.0,
    max_sentence_words=34,
    soft_max_words=1400,
    ideal_max_fk_grade=13.5,
    min_bullet_block_ratio=0.10,
    max_bullet_block_ratio=0.45,
    min_bold_lead_bullet_ratio=0.0,
    min_single_sentence_para_ratio=0.15,
    max_single_sentence_para_ratio=0.60,
    min_enterprise_pronouns_per_1k=12.0,
    min_collective_pronouns_count=3,
    min_numbers_per_1k=2.5,
    min_trust_pillar_hits=2,
    min_fk_grade=9.0,
    max_fk_grade=16.5,
    min_sentence_length_cv=0.28,
    allow_first_person_singular=False,
    allow_markdown_tables=False,
    allow_exclamation_marks=False,
    allow_emojis=False,
    require_commitment_closing=True,
)


# Applied Engineering / Technical Practitioner Profile
# Empirically calibrated against 11 public engineering posts
# (9 Category B industry blogs + 2 applied cloud technical explainer/playbook benchmarks).
CLOUD_TECHNICAL_PROFILE = VoiceProfile(
    name="technical",
    executive_weight=0.0,
    technical_weight=1.0,
    max_para_words=145,
    min_avg_para_words=20.0,
    max_avg_para_words=72.0,
    min_avg_sentence_words=13.0,
    max_avg_sentence_words=24.0,
    max_sentence_words=44,
    soft_max_words=3500,
    ideal_max_fk_grade=14.5,
    min_bullet_block_ratio=0.0,
    max_bullet_block_ratio=0.45,
    min_bold_lead_bullet_ratio=0.0,
    min_single_sentence_para_ratio=0.10,
    max_single_sentence_para_ratio=0.65,
    min_enterprise_pronouns_per_1k=6.0,
    min_collective_pronouns_count=0,
    min_numbers_per_1k=1.5,
    min_trust_pillar_hits=0,
    min_fk_grade=7.0,
    max_fk_grade=16.5,
    min_sentence_length_cv=0.34,
    allow_first_person_singular=True,
    allow_markdown_tables=True,
    allow_exclamation_marks=True,
    allow_emojis=False,
    require_commitment_closing=False,
)


SETTING_DIMENSIONS = (
    "voice_pronouns",
    "structure",
    "cadence",
    "proof",
    "governance",
    "tables",
    "closing",
)


def resolve_voice_profile(
    voice: str = "executive",
    executive_weight: Optional[float] = None,
    technical_weight: Optional[float] = None,
    mix: Optional[Dict[str, str]] = None,
) -> VoiceProfile:
    """Resolve a VoiceProfile from a named preset, numeric weights, or per-setting mix."""
    v = (voice or "executive").strip().lower()

    if mix:
        base = EXECUTIVE_PROFILE
        for dim, choice in mix.items():
            c = choice.strip().lower()
            src = EXECUTIVE_PROFILE if c == "executive" else CLOUD_TECHNICAL_PROFILE
            if dim == "voice_pronouns":
                base = replace(
                    base,
                    allow_first_person_singular=src.allow_first_person_singular,
                    allow_exclamation_marks=src.allow_exclamation_marks,
                    min_enterprise_pronouns_per_1k=src.min_enterprise_pronouns_per_1k,
                    min_collective_pronouns_count=src.min_collective_pronouns_count,
                )
            elif dim == "structure":
                base = replace(
                    base,
                    min_bullet_block_ratio=src.min_bullet_block_ratio,
                    max_bullet_block_ratio=src.max_bullet_block_ratio,
                    min_bold_lead_bullet_ratio=src.min_bold_lead_bullet_ratio,
                )
            elif dim == "cadence":
                base = replace(
                    base,
                    max_para_words=src.max_para_words,
                    min_avg_para_words=src.min_avg_para_words,
                    max_avg_para_words=src.max_avg_para_words,
                    min_avg_sentence_words=src.min_avg_sentence_words,
                    max_avg_sentence_words=src.max_avg_sentence_words,
                    max_sentence_words=src.max_sentence_words,
                    soft_max_words=src.soft_max_words,
                    ideal_max_fk_grade=src.ideal_max_fk_grade,
                    min_fk_grade=src.min_fk_grade,
                    max_fk_grade=src.max_fk_grade,
                    min_sentence_length_cv=src.min_sentence_length_cv,
                )
            elif dim == "proof":
                base = replace(base, min_numbers_per_1k=src.min_numbers_per_1k)
            elif dim == "governance":
                base = replace(base, min_trust_pillar_hits=src.min_trust_pillar_hits)
            elif dim == "tables":
                base = replace(base, allow_markdown_tables=src.allow_markdown_tables)
            elif dim == "closing":
                base = replace(base, require_commitment_closing=src.require_commitment_closing)
        e_count = sum(1 for val in mix.values() if val.strip().lower() == "executive")
        t_count = len(mix) - e_count
        total = max(1, e_count + t_count)
        return replace(
            base,
            name="custom-mix",
            executive_weight=round(e_count / total, 2),
            technical_weight=round(t_count / total, 2),
        )

    if executive_weight is not None or technical_weight is not None:
        ew = 1.0 if executive_weight is None else float(executive_weight)
        tw = (1.0 - ew) if technical_weight is None else float(technical_weight)
        total = ew + tw
        if total <= 0:
            ew, tw = 1.0, 0.0
        else:
            ew, tw = ew / total, tw / total
        if ew >= 0.999:
            return EXECUTIVE_PROFILE
        if tw >= 0.999:
            return CLOUD_TECHNICAL_PROFILE
        return _interpolate_profiles(ew, tw)

    if v in ("technical", "practitioner", "engineering"):
        return CLOUD_TECHNICAL_PROFILE
    if v == "blend":
        return _interpolate_profiles(0.5, 0.5)
    return EXECUTIVE_PROFILE


def _interpolate_profiles(ew: float, tw: float) -> VoiceProfile:
    e = EXECUTIVE_PROFILE
    t = CLOUD_TECHNICAL_PROFILE
    return VoiceProfile(
        name="blend",
        executive_weight=round(ew, 2),
        technical_weight=round(tw, 2),
        max_para_words=int(round(ew * e.max_para_words + tw * t.max_para_words)),
        min_avg_para_words=round(ew * e.min_avg_para_words + tw * t.min_avg_para_words, 1),
        max_avg_para_words=round(ew * e.max_avg_para_words + tw * t.max_avg_para_words, 1),
        min_avg_sentence_words=round(ew * e.min_avg_sentence_words + tw * t.min_avg_sentence_words, 1),
        max_avg_sentence_words=round(ew * e.max_avg_sentence_words + tw * t.max_avg_sentence_words, 1),
        max_sentence_words=int(round(ew * e.max_sentence_words + tw * t.max_sentence_words)),
        soft_max_words=int(round(ew * e.soft_max_words + tw * t.soft_max_words)),
        ideal_max_fk_grade=round(ew * e.ideal_max_fk_grade + tw * t.ideal_max_fk_grade, 1),
        min_bullet_block_ratio=round(ew * e.min_bullet_block_ratio + tw * t.min_bullet_block_ratio, 2),
        max_bullet_block_ratio=round(ew * e.max_bullet_block_ratio + tw * t.max_bullet_block_ratio, 2),
        min_bold_lead_bullet_ratio=round(ew * e.min_bold_lead_bullet_ratio + tw * t.min_bold_lead_bullet_ratio, 2),
        min_single_sentence_para_ratio=round(
            ew * e.min_single_sentence_para_ratio + tw * t.min_single_sentence_para_ratio, 2
        ),
        max_single_sentence_para_ratio=round(
            ew * e.max_single_sentence_para_ratio + tw * t.max_single_sentence_para_ratio, 2
        ),
        min_enterprise_pronouns_per_1k=round(
            ew * e.min_enterprise_pronouns_per_1k + tw * t.min_enterprise_pronouns_per_1k, 1
        ),
        min_collective_pronouns_count=int(
            round(ew * e.min_collective_pronouns_count + tw * t.min_collective_pronouns_count)
        ),
        min_numbers_per_1k=round(ew * e.min_numbers_per_1k + tw * t.min_numbers_per_1k, 1),
        min_trust_pillar_hits=int(round(ew * e.min_trust_pillar_hits + tw * t.min_trust_pillar_hits)),
        min_fk_grade=round(ew * e.min_fk_grade + tw * t.min_fk_grade, 1),
        max_fk_grade=round(ew * e.max_fk_grade + tw * t.max_fk_grade, 1),
        min_sentence_length_cv=round(ew * e.min_sentence_length_cv + tw * t.min_sentence_length_cv, 3),
        allow_first_person_singular=(tw >= 0.5),
        allow_markdown_tables=(tw >= 0.5),
        allow_exclamation_marks=(tw > 0.5),
        allow_emojis=False,
        require_commitment_closing=(ew >= 0.5),
    )
