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

"""OpenTelemetry-compatible trace & span recorder (live/).

Records structured nested spans using OpenTelemetry GenAI semantic conventions
(gen_ai.system, gen_ai.request.model, gen_ai.usage.*, mcp.tool.name) so every
agent step is visible in the built-in /traces waterfall viewer and exportable
as standard OTLP JSON to Cloud Trace or any OpenTelemetry backend.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator
import uuid


def _otel_any_value(val: Any) -> dict[str, Any]:
    if isinstance(val, bool):
        return {"boolValue": val}
    if isinstance(val, int):
        return {"intValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    return {"stringValue": str(val)}


def _connect_trace_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@dataclass
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    start_time_ms: float
    end_time_ms: float = 0.0
    duration_ms: float = 0.0
    status: str = "OK"
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "start_time_ms": round(self.start_time_ms, 2),
            "end_time_ms": round(self.end_time_ms, 2),
            "duration_ms": round(self.duration_ms, 2),
            "status": self.status,
            "attributes": self.attributes,
        }


class TraceRecorder:
    """Records one complete end-to-end agent trace with nested child spans."""

    def __init__(self, db_path: Path, service_name: str = "vibeconf-concierge-live") -> None:
        self.db_path = db_path
        self.service_name = service_name
        self.trace_id = uuid.uuid4().hex
        self.spans: list[SpanRecord] = []
        self._stack: list[SpanRecord] = []
        self._t0 = time.perf_counter()
        self._wall_start_ns = time.time_ns()

    def _rel_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0

    @contextmanager
    def span(
        self, name: str, attributes: dict[str, Any] | None = None
    ) -> Iterator[SpanRecord]:
        parent_id = self._stack[-1].span_id if self._stack else None
        rec = SpanRecord(
            trace_id=self.trace_id,
            span_id=uuid.uuid4().hex[:16],
            parent_span_id=parent_id,
            name=name,
            start_time_ms=self._rel_ms(),
            attributes=dict(attributes or {}),
        )
        self.spans.append(rec)
        self._stack.append(rec)
        try:
            yield rec
        except Exception as exc:
            rec.status = "ERROR"
            rec.attributes["error.message"] = str(exc)
            raise
        finally:
            rec.end_time_ms = self._rel_ms()
            rec.duration_ms = max(0.2, rec.end_time_ms - rec.start_time_ms)
            self._stack.pop()

    def save(self, summary: str, attendee_id: int) -> None:
        init_trace_table(self.db_path)
        total_ms = max((s.end_time_ms for s in self.spans), default=0.0)
        has_err = any(s.status == "ERROR" for s in self.spans)
        conn = _connect_trace_db(self.db_path)
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO otel_traces
                    (trace_id, service_name, attendee_id, summary, status, total_ms, spans_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.trace_id,
                    self.service_name,
                    attendee_id,
                    summary[:160],
                    "ERROR" if has_err else "OK",
                    round(total_ms, 2),
                    json.dumps([s.to_dict() for s in self.spans]),
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def to_otlp_json(self) -> dict[str, Any]:
        """Export trace in standard OpenTelemetry OTLP/JSON shape (Cloud Trace compatible)."""
        otlp_spans = []
        for s in self.spans:
            start_ns = self._wall_start_ns + int(s.start_time_ms * 1_000_000)
            end_ns = self._wall_start_ns + int(max(s.end_time_ms, s.start_time_ms) * 1_000_000)
            otlp_spans.append(
                {
                    "traceId": s.trace_id,
                    "spanId": s.span_id,
                    "parentSpanId": s.parent_span_id or "",
                    "name": s.name,
                    "startTimeUnixNano": str(start_ns),
                    "endTimeUnixNano": str(end_ns),
                    "status": {"code": 2 if s.status == "ERROR" else 1},
                    "attributes": [
                        {"key": k, "value": _otel_any_value(v)}
                        for k, v in s.attributes.items()
                    ],
                }
            )
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": self.service_name}}
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "vibeconf.otel.genai", "version": "1.0.0"},
                            "spans": otlp_spans,
                        }
                    ],
                }
            ]
        }


def init_trace_table(db_path: Path) -> None:
    conn = _connect_trace_db(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS otel_traces (
                trace_id TEXT PRIMARY KEY,
                service_name TEXT NOT NULL,
                attendee_id INTEGER NOT NULL,
                summary TEXT NOT NULL,
                status TEXT NOT NULL,
                total_ms REAL NOT NULL,
                spans_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def list_traces(db_path: Path, limit: int = 20) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), 50))
    init_trace_table(db_path)
    conn = _connect_trace_db(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM otel_traces ORDER BY rowid DESC LIMIT ?", (capped,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["spans"] = json.loads(d.pop("spans_json"))
            out.append(d)
        return out
    finally:
        conn.close()
