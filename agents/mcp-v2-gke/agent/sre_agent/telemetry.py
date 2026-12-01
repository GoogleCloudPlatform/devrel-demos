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

"""Tracing helpers.

ADK's web server sets up the OpenTelemetry providers from the standard
OTEL_EXPORTER_OTLP_* variables (OTLP over HTTP), and ADK's own MCP tools put
the W3C trace context into `_meta` on every tools/call. The agent's own MCP
calls (the code-mode bridge and the approval tool) do the same with
`trace_meta()`, so fleet-ops and the Google-managed servers parent their spans
under the agent's.
"""

from __future__ import annotations

import logging
import os

from opentelemetry import propagate
from opentelemetry import trace

logger = logging.getLogger(__name__)

_TRACER_NAME = "sre_agent"


def tracer() -> trace.Tracer:
    return trace.get_tracer(_TRACER_NAME)


def trace_meta() -> dict[str, str] | None:
    """The current trace context as MCP `_meta` entries (traceparent, tracestate)."""
    carrier: dict[str, str] = {}
    propagate.get_global_textmap().inject(carrier=carrier)
    return carrier or None


def otlp_configured() -> bool:
    return any(
        os.environ.get(name)
        for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    )


def setup_from_env() -> None:
    """Sets up OTLP over HTTP for processes that don't run ADK's web server.

    A no-op without OTEL_EXPORTER_OTLP_ENDPOINT, or when a tracer provider is
    already installed.
    """
    if not otlp_configured():
        return
    if not isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
        return
    from google.adk.telemetry.setup import maybe_set_otel_providers

    maybe_set_otel_providers()
    logger.info("OTLP export enabled")
