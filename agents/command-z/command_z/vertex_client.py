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

"""Direct Vertex AI Gemini REST client using container-safe ADC tokens (unary & SSE)."""

from __future__ import annotations

import json
from typing import Any

import requests

from command_z import config
from command_z.auth import get_access_token

__all__ = ["call_vertex_gemini"]


def call_vertex_gemini(
    model: str,
    contents: list[dict[str, Any]],
    system_instruction: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    thinking_level: str = "LOW",
    json_mode: bool = False,
    max_output_tokens: int = 8192,
    use_sse: bool = False,
) -> dict[str, Any]:
    if not config.PROJECT_ID:
        raise RuntimeError("COMMAND_Z_PROJECT_ID is not configured.")

    method = "streamGenerateContent?alt=sse" if use_sse else "generateContent"
    url = (
        f"https://aiplatform.googleapis.com/v1beta1/projects/{config.PROJECT_ID}"
        f"/locations/global/publishers/google/models/{model}:{method}"
    )
    body: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "maxOutputTokens": max_output_tokens,
            "temperature": 0.2,
            "thinkingConfig": {"thinkingLevel": thinking_level},
        },
    }
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": system_instruction}]}
    if tools:
        body["tools"] = tools

    headers = {
        "Authorization": f"Bearer {get_access_token()}",
        "Content-Type": "application/json",
    }

    if not use_sse:
        resp = requests.post(url, headers=headers, json=body, timeout=90)
        if not resp.ok:
            raise RuntimeError(f"Vertex Gemini HTTP {resp.status_code}: {resp.text[:800]}")
        return resp.json()

    resp = requests.post(url, headers=headers, json=body, timeout=90, stream=True)
    if not resp.ok:
        raise RuntimeError(f"Vertex Gemini SSE HTTP {resp.status_code}: {resp.text[:800]}")

    collected_parts: list[dict[str, Any]] = []
    finish_reason = "STOP"
    for raw_line in resp.iter_lines(decode_unicode=True):
        if not raw_line or not raw_line.startswith("data:"):
            continue
        payload_str = raw_line[5:].strip()
        if not payload_str or payload_str == "[DONE]":
            continue
        chunk = json.loads(payload_str)
        cands = chunk.get("candidates") or []
        if not cands:
            continue
        if cands[0].get("finishReason"):
            finish_reason = cands[0]["finishReason"]
        for p in (cands[0].get("content") or {}).get("parts") or []:
            collected_parts.append(p)
    return {"candidates": [{"content": {"parts": collected_parts}, "finishReason": finish_reason}]}
