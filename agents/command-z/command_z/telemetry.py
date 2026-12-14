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

"""Lightweight Google Cloud Trace v2 span emitter with W3C traceparent propagation.

Writes real spans directly to cloudtrace.googleapis.com/v2/projects/{project}/traces:batchWrite
using ADC so all three services stitch into one distributed Cloud Trace without heavy OTel
dependency conflicts. Always fails open if Trace API is unreachable or disabled.
"""

from __future__ import annotations

import datetime
import secrets
from typing import Any
from urllib.parse import quote

import httpx

from command_z import config
from command_z.auth import get_access_token

__all__ = [
    "TraceContext",
    "cloud_trace_url",
    "emit_span",
    "new_trace_context",
    "parse_traceparent",
]


class TraceContext:
    """W3C traceparent container passed explicitly per call (never module-global mutable state)."""

    def __init__(self, trace_id: str, parent_span_id: str | None = None) -> None:
        self.trace_id = trace_id
        self.parent_span_id = parent_span_id

    def child_span_id(self) -> str:
        return secrets.token_hex(8)

    def traceparent_header(self, span_id: str | None = None) -> str:
        sid = span_id or self.parent_span_id or self.child_span_id()
        return f"00-{self.trace_id}-{sid}-01"

    def console_url(self, project_id: str | None = None) -> str:
        return cloud_trace_url(self.trace_id, project_id or config.PROJECT_ID)


def new_trace_context() -> TraceContext:
    return TraceContext(trace_id=secrets.token_hex(16), parent_span_id=None)


def parse_traceparent(header_value: str | None) -> TraceContext:
    """Parse W3C traceparent (`00-<32hex>-<16hex>-<flags>`) or start a fresh TraceContext."""
    raw = (header_value or "").strip()
    parts = raw.split("-")
    if len(parts) == 4 and len(parts[1]) == 32 and len(parts[2]) == 16:
        try:
            int(parts[1], 16)
            int(parts[2], 16)
            return TraceContext(trace_id=parts[1].lower(), parent_span_id=parts[2].lower())
        except ValueError:
            pass
    return new_trace_context()


def cloud_trace_url(trace_id: str, project_id: str | None = None) -> str:
    pid = (project_id or config.PROJECT_ID).strip()
    if not pid or not trace_id:
        return ""
    q = quote(f"trace_id={trace_id}", safe="")
    return f"https://console.cloud.google.com/traces/explorer;query={q}?project={pid}"


def _fmt_ts(dt: datetime.datetime) -> str:
    utc = dt.astimezone(datetime.timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _attr_map(attrs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in attrs.items():
        if v is None:
            continue
        if isinstance(v, bool):
            out[k] = {"boolValue": v}
        elif isinstance(v, int):
            out[k] = {"intValue": str(v)}
        else:
            s = str(v)
            out[k] = {"stringValue": {"value": s[:256], "truncatedByteCount": max(0, len(s) - 256)}}
    return out


def emit_span(
    ctx: TraceContext,
    display_name: str,
    start_time: datetime.datetime,
    end_time: datetime.datetime,
    attributes: dict[str, Any] | None = None,
    span_id: str | None = None,
    status_code: int = 0,
    status_message: str = "",
) -> dict[str, Any]:
    """Export one real span to Cloud Trace v2 API; returns status dict and never raises."""
    sid = span_id or ctx.child_span_id()
    result: dict[str, Any] = {
        "trace_id": ctx.trace_id,
        "span_id": sid,
        "exported": False,
        "console_url": ctx.console_url(),
    }
    if not config.ENABLE_CLOUD_TRACE or not config.PROJECT_ID:
        return result

    span_body: dict[str, Any] = {
        "name": f"projects/{config.PROJECT_ID}/traces/{ctx.trace_id}/spans/{sid}",
        "spanId": sid,
        "displayName": {"value": display_name[:128], "truncatedByteCount": 0},
        "startTime": _fmt_ts(start_time),
        "endTime": _fmt_ts(end_time),
        "attributes": {
            "attributeMap": _attr_map(
                {
                    "service.name": config.SERVICE_NAME,
                    "deployment.mode": config.RUNTIME_MODE,
                    **(attributes or {}),
                }
            )
        },
        "status": {"code": status_code, "message": status_message[:256]},
    }
    if ctx.parent_span_id:
        span_body["parentSpanId"] = ctx.parent_span_id

    url = f"https://cloudtrace.googleapis.com/v2/projects/{config.PROJECT_ID}/traces:batchWrite"
    try:
        token = get_access_token()
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"spans": [span_body]},
            timeout=4.0,
        )
        result["exported"] = resp.is_success
        if not resp.is_success:
            result["error"] = f"HTTP {resp.status_code}"
    except Exception as exc:
        result["error"] = type(exc).__name__
    return result
