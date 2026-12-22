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

"""Reference pattern: Google Cloud ADK agent with native OpenTelemetry -> Cloud Trace.

This file is a concise production reference snippet (requires google-adk and
opentelemetry-exporter-gcp-trace when deployed to Cloud Run or Vertex AI Agent Engine).
"""

from __future__ import annotations

# Example wiring when using Google's Agent Development Kit (ADK):
#
#   pip install google-adk opentelemetry-sdk opentelemetry-exporter-gcp-trace
#
#   from google.adk.agents import Agent
#   from opentelemetry import trace
#   from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
#   from opentelemetry.sdk.trace import TracerProvider
#   from opentelemetry.sdk.trace.export import BatchSpanProcessor
#
#   provider = TracerProvider()
#   provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter()))
#   trace.set_tracer_provider(provider)
#
#   concierge_agent = Agent(
#       name="vibeconf_concierge",
#       model="gemini-2.5-flash",
#       instruction="Help attendees with tickets and workshops using verified tools only.",
#       tools=[get_my_badge, request_vip_upgrade, issue_refund, reschedule_workshop],
#   )
#
# ADK automatically emits OpenTelemetry spans for:
#   - agent_run (root lifecycle)
#   - call_llm (model name, latency, input/output tokens)
#   - execute_tool / MCP calls (tool name, structured status, errors)
