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

"""Command-Z: Modular Post-Quarantine Blast Radius & Per-Run Undo for AI Agents.

Zero eager cloud SDK imports at package load time so third-party connectors,
sandboxed agent services, and offline unit tests can import the core contract
and orchestrator without requiring Google Cloud credentials or database clients.
"""

from __future__ import annotations

from command_z.connector import (
    ConnectorRegistry,
    ConnectorRewindOutcome,
    InMemoryIntentStore,
    IntentStore,
    QuarantinedRunError,
    RecoveryConnector,
    RewindCapability,
    RewindContext,
    ToolCallContext,
    ToolSpec,
)
from command_z.report import build_remediation_report, render_markdown_dossier
from command_z.spanner_planner import (
    SpannerSchemaConfig,
    TableSpec,
    plan_unit_rewinds,
    verify_unit_matches_agent_after_state,
)

__all__ = [
    "ConnectorRegistry",
    "ConnectorRewindOutcome",
    "InMemoryIntentStore",
    "IntentStore",
    "QuarantinedRunError",
    "RecoveryConnector",
    "RewindCapability",
    "RewindContext",
    "SpannerSchemaConfig",
    "TableSpec",
    "ToolCallContext",
    "ToolSpec",
    "build_remediation_report",
    "plan_unit_rewinds",
    "render_markdown_dossier",
    "verify_unit_matches_agent_after_state",
]
