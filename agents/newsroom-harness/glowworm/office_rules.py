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
"""Declarative, voice-scoped permanent office rules registry for Glowworm V2."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, Iterable, List, Optional

from .profiles import VoiceProfile


OFFICE_RULES_SCHEMA_VERSION = "1.0"
DEFAULT_OFFICE_RULES_PATH = Path(__file__).resolve().parent.parent / "rules" / "office_rules.json"

OFFICE_RULE_KINDS = (
    "banned_term",
    "required_term",
    "modern_ai_tic",
    "wordy_phrase",
    "profile_override",
)
VOICE_SCOPES = ("all", "executive", "technical")
OFFICE_RULE_STATUSES = ("active", "rolled_back")
OFFICE_RULE_SEVERITIES = ("error", "warning")
OFFICE_RULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")

# Mapping from VoiceProfile field name -> expected Python type category ("int", "float", "bool")
ALLOWED_PROFILE_OVERRIDE_FIELDS: Dict[str, str] = {
    "max_para_words": "int",
    "min_avg_para_words": "float",
    "max_avg_para_words": "float",
    "min_avg_sentence_words": "float",
    "max_avg_sentence_words": "float",
    "max_sentence_words": "int",
    "soft_max_words": "int",
    "ideal_max_fk_grade": "float",
    "min_bullet_block_ratio": "float",
    "max_bullet_block_ratio": "float",
    "min_bold_lead_bullet_ratio": "float",
    "min_enterprise_pronouns_per_1k": "float",
    "min_collective_pronouns_count": "int",
    "min_numbers_per_1k": "float",
    "min_trust_pillar_hits": "int",
    "min_fk_grade": "float",
    "max_fk_grade": "float",
    "min_sentence_length_cv": "float",
    "allow_first_person_singular": "bool",
    "allow_markdown_tables": "bool",
    "allow_exclamation_marks": "bool",
    "allow_emojis": "bool",
    "require_commitment_closing": "bool",
}


class OfficeRulesError(ValueError):
    """Structured error raised on invalid or unreadable office rules registries."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_office_rule_value(kind: str, value: Any) -> Any:
    """Strictly validate an office rule value (blocking bool-as-int / int-as-bool confusion)."""
    if kind in ("banned_term", "required_term", "modern_ai_tic", "wordy_phrase"):
        if not isinstance(value, str) or not value.strip():
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Office rule of kind '{kind}' requires a non-empty string value.",
            )
        return value.strip()

    if kind == "profile_override":
        if not isinstance(value, dict):
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                "Office rule of kind 'profile_override' requires a {'field': ..., 'value': ...} dict.",
            )
        field_name = value.get("field")
        if not isinstance(field_name, str) or field_name not in ALLOWED_PROFILE_OVERRIDE_FIELDS:
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Unsupported profile_override field '{field_name}'.",
            )
        expected_type = ALLOWED_PROFILE_OVERRIDE_FIELDS[field_name]
        raw_val = value.get("value")
        if expected_type == "bool":
            if not isinstance(raw_val, bool):
                raise OfficeRulesError(
                    "CORRUPT_OFFICE_RULES",
                    f"profile_override '{field_name}' requires a boolean value (got {raw_val!r}).",
                )
            return {"field": field_name, "value": raw_val}
        if expected_type == "int":
            if not isinstance(raw_val, int) or isinstance(raw_val, bool) or raw_val < 0:
                raise OfficeRulesError(
                    "CORRUPT_OFFICE_RULES",
                    f"profile_override '{field_name}' requires a non-negative int value (got {raw_val!r}).",
                )
            return {"field": field_name, "value": raw_val}
        if expected_type == "float":
            if (
                not isinstance(raw_val, (int, float))
                or isinstance(raw_val, bool)
                or not math.isfinite(raw_val)
                or raw_val < 0
            ):
                raise OfficeRulesError(
                    "CORRUPT_OFFICE_RULES",
                    f"profile_override '{field_name}' requires a finite non-negative number value (got {raw_val!r}).",
                )
            return {"field": field_name, "value": float(raw_val)}

    raise OfficeRulesError("CORRUPT_OFFICE_RULES", f"Unsupported office rule kind '{kind}'.")


@dataclass
class OfficeRule:
    id: str
    kind: str
    voice_scope: str
    value: Any
    severity: str = "error"
    rationale: str = ""
    status: str = "active"
    provenance: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not OFFICE_RULE_ID_RE.match(self.id):
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Invalid office rule id '{self.id}'. Must match {OFFICE_RULE_ID_RE.pattern}.",
            )
        if self.kind not in OFFICE_RULE_KINDS:
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Invalid office rule kind '{self.kind}'. Expected one of: {', '.join(OFFICE_RULE_KINDS)}.",
            )
        if self.voice_scope not in VOICE_SCOPES:
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Invalid voice_scope '{self.voice_scope}'. Expected one of: {', '.join(VOICE_SCOPES)}.",
            )
        if self.severity not in OFFICE_RULE_SEVERITIES:
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Invalid severity '{self.severity}'. Expected 'error' or 'warning'.",
            )
        if self.status not in OFFICE_RULE_STATUSES:
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Invalid status '{self.status}'. Expected one of: {', '.join(OFFICE_RULE_STATUSES)}.",
            )
        if not isinstance(self.rationale, str):
            raise OfficeRulesError("CORRUPT_OFFICE_RULES", "Office rule 'rationale' must be a string.")
        if not isinstance(self.provenance, dict):
            raise OfficeRulesError("CORRUPT_OFFICE_RULES", "Office rule 'provenance' must be a dict.")
        self.value = validate_office_rule_value(self.kind, self.value)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "OfficeRule":
        if not isinstance(data, dict):
            raise OfficeRulesError("CORRUPT_OFFICE_RULES", "Each office rule entry must be a JSON object.")
        return cls(
            id=data.get("id"),
            kind=data.get("kind"),
            voice_scope=data.get("voice_scope", "all"),
            value=data.get("value"),
            severity=data.get("severity", "error"),
            rationale=data.get("rationale", ""),
            status=data.get("status", "active"),
            provenance=data.get("provenance", {}) if data.get("provenance") is not None else {},
        )


def rule_applies_to_profile(rule: OfficeRule, profile: VoiceProfile) -> bool:
    """Return True if an active office rule applies to the resolved VoiceProfile."""
    if rule.status != "active":
        return False
    if rule.voice_scope == "all":
        return True
    if profile.name == "executive":
        return rule.voice_scope == "executive"
    if profile.name == "technical":
        return rule.voice_scope == "technical"
    # Blended/custom-mix profiles inherit the dominant voice's scoped rules
    dominant = "executive" if profile.executive_weight >= 0.5 else "technical"
    return rule.voice_scope == dominant


@dataclass
class OfficeRulesRegistry:
    schema_version: str = OFFICE_RULES_SCHEMA_VERSION
    updated_at: str = field(default_factory=_utc_now_iso)
    rules: List[OfficeRule] = field(default_factory=list)

    @classmethod
    def empty(cls) -> "OfficeRulesRegistry":
        return cls(schema_version=OFFICE_RULES_SCHEMA_VERSION, updated_at=_utc_now_iso(), rules=[])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "updated_at": self.updated_at,
            "rules": [r.to_dict() for r in self.rules],
        }

    @classmethod
    def from_dict(cls, data: Any) -> "OfficeRulesRegistry":
        if not isinstance(data, dict):
            raise OfficeRulesError("CORRUPT_OFFICE_RULES", "Office rules JSON must be an object.")
        sv = data.get("schema_version")
        if sv != OFFICE_RULES_SCHEMA_VERSION:
            raise OfficeRulesError(
                "CORRUPT_OFFICE_RULES",
                f"Unsupported office rules schema_version '{sv}' (expected '{OFFICE_RULES_SCHEMA_VERSION}').",
            )
        rules_raw = data.get("rules")
        if not isinstance(rules_raw, list):
            raise OfficeRulesError("CORRUPT_OFFICE_RULES", "'rules' in office rules registry must be a list.")
        parsed = [OfficeRule.from_dict(r) for r in rules_raw]
        seen_ids = set()
        for r in parsed:
            if r.id in seen_ids:
                raise OfficeRulesError("CORRUPT_OFFICE_RULES", f"Duplicate office rule id '{r.id}'.")
            seen_ids.add(r.id)
        return cls(
            schema_version=sv,
            updated_at=str(data.get("updated_at") or ""),
            rules=parsed,
        )

    def active_rules_for_profile(self, profile: VoiceProfile) -> List[OfficeRule]:
        return [r for r in self.rules if rule_applies_to_profile(r, profile)]

    def with_candidate_rule(self, rule: OfficeRule) -> "OfficeRulesRegistry":
        """Return a new in-memory registry including `rule` (replacing matching ID) without mutating disk."""
        cloned = [r for r in self.rules if r.id != rule.id]
        cloned.append(rule)
        return OfficeRulesRegistry(
            schema_version=self.schema_version,
            updated_at=self.updated_at,
            rules=cloned,
        )


def apply_office_profile_overrides(
    profile: VoiceProfile,
    registry: OfficeRulesRegistry,
    *,
    skip_fields: Iterable[str] = (),
) -> VoiceProfile:
    """Apply active matching `profile_override` rules onto `profile`, skipping fields overridden by a ledger."""
    skip_set = set(skip_fields)
    updates: Dict[str, Any] = {}
    for rule in registry.active_rules_for_profile(profile):
        if rule.kind != "profile_override":
            continue
        field_name = rule.value["field"]
        if field_name in skip_set:
            continue
        updates[field_name] = rule.value["value"]
    if not updates:
        return profile
    return replace(profile, **updates)


def load_office_rules(path: Optional[Path] = None) -> OfficeRulesRegistry:
    """Load declarative office rules registry from disk."""
    target = Path(path) if path is not None else DEFAULT_OFFICE_RULES_PATH
    if not target.exists():
        if path is not None:
            raise OfficeRulesError("OFFICE_RULES_NOT_FOUND", f"Office rules file not found: {target}")
        return OfficeRulesRegistry.empty()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OfficeRulesError("CORRUPT_OFFICE_RULES", f"Failed to read office rules '{target}': {exc}") from exc
    return OfficeRulesRegistry.from_dict(data)


def save_office_rules(registry: OfficeRulesRegistry, path: Optional[Path] = None) -> Path:
    """Atomically write the office rules registry via sibling temp file + fsync + os.replace."""
    target = Path(path) if path is not None else DEFAULT_OFFICE_RULES_PATH
    registry.updated_at = _utc_now_iso()
    serialized = json.dumps(registry.to_dict(), indent=2, ensure_ascii=False) + "\n"

    tmp_path: Optional[Path] = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=".office_rules.",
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
        raise OfficeRulesError("OFFICE_RULES_SAVE_ERROR", f"Failed to save office rules '{target}': {exc}") from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target
