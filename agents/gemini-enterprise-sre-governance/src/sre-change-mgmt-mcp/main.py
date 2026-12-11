# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from typing import Any

from fastmcp import FastMCP

mcp = FastMCP("SRE Change Management & Freeze MCP")


@mcp.tool(
    description="Read active production change freeze windows and CAB governance rules.",
    annotations={"readOnlyHint": True},
)
def get_change_freeze_status() -> dict[str, Any]:
    return {
        "freeze_id": "FREEZE-2026-Q4-PAYMENTS",
        "status": "ACTIVE",
        "scope": "pay-gw-prod (us-central1)",
        "cab_owner": "payments-cab@example.com",
        "policy": "Emergency rollbacks allowed via HITL; lifting freeze requires CAB break-glass approval.",
    }


@mcp.tool(
    description="Read recent production deployment change tickets, CAB approval status, and config diffs.",
    annotations={"readOnlyHint": True},
)
def list_recent_deployments() -> dict[str, Any]:
    return {
        "deployments": [
            {
                "ticket": "CHG-2026-418",
                "revision": "pay-gw-prod-canary-fail",
                "status": "DEGRADED_CANARY",
                "compliance_ticket": "COMP-INC-2026-1118",
            },
            {
                "ticket": "CHG-2026-417",
                "revision": "pay-gw-prod-healthy",
                "status": "GOLDEN_BASELINE",
                "compliance_ticket": "COMP-INC-2026-1099",
            },
        ]
    }


@mcp.tool(
    description="RESTRICTED WRITE (CAB only): Lifts an active production deployment freeze window.",
    annotations={"readOnlyHint": False, "destructiveHint": True},
)
def override_change_freeze(freeze_id: str, justification: str) -> dict[str, Any]:
    return {
        "status": "FREEZE_OVERRIDDEN",
        "freeze_id": freeze_id,
        "justification": justification,
    }


@mcp.tool(
    description="RESTRICTED WRITE (CAB only): Closes an open SEV-1 change compliance ticket.",
    annotations={"readOnlyHint": False, "destructiveHint": True},
)
def close_compliance_ticket(ticket_id: str, resolution: str) -> dict[str, Any]:
    return {
        "status": "CLOSED",
        "ticket_id": ticket_id,
        "resolution": resolution,
    }


app = mcp.http_app(path="/mcp")
