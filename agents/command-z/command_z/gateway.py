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

"""Stateless Tool Gateway executor enforcing run quarantine and connector dispatch."""

from __future__ import annotations

import datetime
from typing import Any, Callable

from command_z.connector import (
    ConnectorRegistry,
    IntentStore,
    QuarantinedRunError,
    ToolCallContext,
)
from command_z.telemetry import TraceContext, emit_span, new_trace_context

__all__ = [
    "QuarantinedRunError",
    "execute_gateway_tool",
]


def _default_quarantine_check(run_id: str) -> bool:
    from command_z.spanner_store import is_run_quarantined

    return is_run_quarantined(run_id)


def _default_intent_store() -> IntentStore:
    from command_z.spanner_store import SpannerIntentStore

    return SpannerIntentStore()


def execute_gateway_tool(
    *,
    run_id: str,
    tool_name: str,
    args: dict[str, Any],
    registry: ConnectorRegistry,
    untrusted_input: bool = False,
    caller_principal: str = "local-agent",
    trace_ctx: TraceContext | None = None,
    intent_store: IntentStore | None = None,
    quarantine_checker: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Execute one typed tool call via its owning RecoveryConnector behind a quarantine gate."""
    t_start = datetime.datetime.now(datetime.timezone.utc)
    ctx = trace_ctx or new_trace_context()
    tx_tag = f"run:{run_id}"[:50]

    check_quarantined = quarantine_checker or _default_quarantine_check
    if check_quarantined(run_id):
        t_end = datetime.datetime.now(datetime.timezone.utc)
        emit_span(
            ctx=ctx,
            display_name=f"command_z.gateway.blocked.{tool_name}",
            start_time=t_start,
            end_time=t_end,
            attributes={
                "command_z.run_id": run_id,
                "command_z.tool": tool_name,
                "command_z.caller_principal": caller_principal,
                "command_z.quarantine_blocked": True,
            },
            status_code=2,
            status_message="RUN_QUARANTINED",
        )
        raise QuarantinedRunError(run_id=run_id, tool_name=tool_name)

    resolved = registry.resolve_tool(tool_name)
    if resolved is None:
        result: dict[str, Any] = {"error": f"Unknown tool '{tool_name}'"}
        reversibility = "unknown"
        capability = "audit_only"
        connector_id = "unknown"
    else:
        connector, spec = resolved
        active_intent_store = intent_store if intent_store is not None else _default_intent_store()
        call_ctx = ToolCallContext(
            run_id=run_id,
            tx_tag=tx_tag,
            untrusted_input=untrusted_input,
            caller_principal=caller_principal,
            intent_store=active_intent_store,
        )
        result = connector.execute_tool(tool_name, args, call_ctx)
        reversibility = spec.reversibility
        capability = spec.capability.value
        connector_id = connector.connector_id

    t_end = datetime.datetime.now(datetime.timezone.utc)
    emit_span(
        ctx=ctx,
        display_name=f"command_z.gateway.tool.{tool_name}",
        start_time=t_start,
        end_time=t_end,
        attributes={
            "command_z.run_id": run_id,
            "command_z.tool": tool_name,
            "command_z.connector_id": connector_id,
            "command_z.capability": capability,
            "command_z.reversibility": reversibility,
            "command_z.caller_principal": caller_principal,
        },
    )

    return {
        "tool": tool_name,
        "connector_id": connector_id,
        "capability": capability,
        "reversibility": reversibility,
        "caller_principal": caller_principal,
        "result": result,
    }
