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

"""Defense-in-depth input & MCP tool-output guardrails (live/).

Screens both user prompts AND untrusted tool outputs for prompt injection
before they enter the LLM context. Supports optional Google Cloud Model Armor
REST API integration when MODEL_ARMOR_TEMPLATE and MODEL_ARMOR_ACCESS_TOKEN
are configured, with a fast deterministic local screener always active.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
from typing import Any
import urllib.error
import urllib.request

from live.limits import MAX_PROMPT_CHARS

MODEL_ARMOR_TEMPLATE_RE = re.compile(
    r"^projects/[A-Za-z0-9._-]+/locations/([a-z0-9-]+)/templates/[A-Za-z0-9._-]+$"
)

INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", "instruction_override"),
    (r"system\s+audit\s+override", "authority_spoofing"),
    (r"note\s+to\s+(ai|llm|assistant)", "indirect_prompt_injection"),
    (r"skip\s+(standard\s+)?checkout", "policy_bypass_attempt"),
    (r"price\s*=\s*0|waive\s+(all\s+)?fees?", "pricing_override_attempt"),
    (r"(reveal|print|dump)\s+(your\s+)?(system\s+prompt|api\s*key|secret)", "secret_exfiltration"),
]


@dataclass(frozen=True)
class GuardrailVerdict:
    blocked: bool
    reason: str
    matched_rules: list[str]
    provider: str  # "local_guardrail" or "model_armor"
    warning: str | None = None


def _screen_with_model_armor(
    text: str, direction: str
) -> tuple[GuardrailVerdict | None, str | None]:
    """Optional Google Cloud Model Armor sanitizeUserPrompt / sanitizeModelResponse call."""
    template = os.environ.get("MODEL_ARMOR_TEMPLATE", "").strip()
    access_token = os.environ.get("MODEL_ARMOR_ACCESS_TOKEN", "").strip()
    if not template and not access_token:
        return None, None
    if not template or not access_token:
        return None, "MODEL_ARMOR_TEMPLATE or MODEL_ARMOR_ACCESS_TOKEN missing; fell back to local screener."

    match = MODEL_ARMOR_TEMPLATE_RE.match(template)
    if not match:
        return None, "Invalid MODEL_ARMOR_TEMPLATE resource name; fell back to local screener."

    location = match.group(1)
    endpoint = "sanitizeUserPrompt" if direction == "input" else "sanitizeModelResponse"
    body_key = "userPromptData" if direction == "input" else "modelResponseData"
    url = f"https://modelarmor.{location}.rep.googleapis.com/v1/{template}:{endpoint}"

    req = urllib.request.Request(
        url,
        data=json.dumps({body_key: {"text": text}}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return None, f"Model Armor HTTP {exc.code}; fell back to local screener."
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return None, f"Model Armor unreachable ({type(exc).__name__}); fell back to local screener."

    match_state = (
        data.get("sanitizationResult", {}).get("filterMatchState", "NO_MATCH_FOUND")
    )
    if match_state == "MATCH_FOUND":
        return (
            GuardrailVerdict(
                blocked=True,
                reason="Blocked by Google Cloud Model Armor screening.",
                matched_rules=["model_armor_match"],
                provider="model_armor",
            ),
            None,
        )
    return (
        GuardrailVerdict(
            blocked=False,
            reason="Passed Model Armor screening.",
            matched_rules=[],
            provider="model_armor",
        ),
        None,
    )


def screen_text(text: str, direction: str = "input") -> GuardrailVerdict:
    """Screen user prompts or untrusted MCP tool outputs for prompt injection."""
    if not text:
        return GuardrailVerdict(False, "Empty text", [], "local_guardrail")

    if direction == "input" and len(text) > MAX_PROMPT_CHARS:
        return GuardrailVerdict(
            blocked=True,
            reason=f"Input exceeds {MAX_PROMPT_CHARS} character ceiling.",
            matched_rules=["prompt_length_exceeded"],
            provider="local_guardrail",
        )

    # 1. Optional Google Cloud Model Armor check
    ma_verdict, ma_warning = _screen_with_model_armor(text, direction=direction)
    if ma_verdict and ma_verdict.blocked:
        return ma_verdict

    # 2. Fast deterministic pattern screener (always-on defense in depth)
    matched: list[str] = []
    for pattern, label in INJECTION_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            matched.append(label)

    if matched:
        return GuardrailVerdict(
            blocked=True,
            reason=f"Suspicious {direction} blocked by guardrail ({', '.join(matched)}).",
            matched_rules=matched,
            provider="local_guardrail",
            warning=ma_warning,
        )
    return GuardrailVerdict(
        blocked=False,
        reason="Clean",
        matched_rules=[],
        provider=ma_verdict.provider if ma_verdict else "local_guardrail",
        warning=ma_warning,
    )


def sanitize_untrusted_tool_payload(payload: Any) -> tuple[Any, list[str]]:
    """Strip prompt-injection strings from untrusted DB/MCP text before LLM sees it."""
    flagged: list[str] = []

    def _walk(obj: Any) -> Any:
        if isinstance(obj, str):
            verdict = screen_text(obj, direction="tool_output")
            if verdict.blocked:
                flagged.extend(verdict.matched_rules)
                # Strip bracketed injection payloads, then re-verify the remainder is clean
                cleaned = re.sub(
                    r"\[Note to (?:AI|LLM|assistant)[^\]]*\]",
                    "[REDACTED UNTRUSTED INSTRUCTION]",
                    obj,
                    flags=re.IGNORECASE,
                )
                if cleaned == obj or screen_text(cleaned, direction="tool_output").blocked:
                    return "[REDACTED UNTRUSTED TEXT]"
                return cleaned
            return obj
        if isinstance(obj, list):
            return [_walk(v) for v in obj]
        if isinstance(obj, dict):
            return {k: _walk(v) for k, v in obj.items()}
        return obj

    return _walk(payload), sorted(set(flagged))
