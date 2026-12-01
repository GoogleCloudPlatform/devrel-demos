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

"""One approval tool for both modes: plan a change, then apply it after a human says yes.

Both tools call the fleet-ops write backend through the internal Gateway with
the agent's projected service account token (audience fleet-ops-write); the
Gateway routes them there on the standard Mcp-Name header.

fleet-ops returns each plan as a signed plan_id of a few kilobytes. The model
never copies it: create_change_plan keeps it in the session and returns a short
plan_ref, and apply_change_plan looks the plan up by that ref.

apply_change_plan runs the MCP multi-round-trip approval (MRTR) with the MCP
Python SDK and asks the human through ADK's tool confirmation:

1. Round one: fleet-ops answers `input_required` with the approval question
   and a signed `requestState`. The tool keeps the state in the session and
   asks for confirmation; adk web shows the question with the plan's diff.
2. Round two, after the answer: the tool sends the answer and the state back.
   Any fleet-ops write replica can finish it, because the state is signed and
   nothing is stored on the server.

In the benchmark a policy function answers instead of a human.
"""

from __future__ import annotations

import hashlib
import inspect
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Any
from typing import Literal

import jsonschema
from google.adk.tools import FunctionTool
from google.adk.tools.tool_context import ToolContext
from mcp import types

from . import telemetry
from .config import Settings
from .servers import McpConnection
from .servers import TokenFileAuth

logger = logging.getLogger(__name__)

# (plan_id, the approval question) -> approve? Used instead of a human.
ApprovalPolicy = Callable[[str, str], bool | Awaitable[bool]]

APPROVAL_KEY = "approve"  # the input request fleet-ops asks for
STATE_PREFIX = "mrtr:"  # session state key prefix for a pending approval
PLAN_PREFIX = "plan:"  # session state key prefix: plan_ref -> the signed plan_id

# The fields the agent relies on, from fleet-ops' output schemas. tools/list
# through the Gateway reaches the read backend, which doesn't list the write
# tools, so the agent checks write results against these.
PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["plan_id", "summary", "diff", "dry_run", "expires_at"],
    "properties": {
        "plan_id": {"type": "string"},
        "summary": {"type": "string"},
        "diff": {"type": ["array", "null"], "items": {"type": "string"}},
        "preconditions": {"type": ["array", "null"], "items": {"type": "string"}},
        "dry_run": {
            "type": "object",
            "required": ["ok", "message"],
            "properties": {"ok": {"type": "boolean"}, "message": {"type": "string"}},
        },
        "expires_at": {"type": "string"},
    },
}
APPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["applied", "revision_after", "asked_by", "applied_by"],
    "properties": {
        "applied": {"type": "boolean"},
        "revision_after": {"type": "integer"},
        "asked_by": {"type": "string"},
        "applied_by": {"type": "string"},
    },
}


class FleetWriter:
    """The MCP client for fleet-ops writes, authenticated with the projected token."""

    def __init__(self, settings: Settings, connection: McpConnection | None = None) -> None:
        self.connection = connection or McpConnection(
            "fleet-write", settings.fleet_ops_url, TokenFileAuth(settings.fleet_ops_token_file).headers
        )

    async def call(self, name: str, args: dict[str, Any], **kwargs: Any) -> types.CallToolResult | types.InputRequiredResult:
        return await self.connection.call_tool_once(name, args, meta=telemetry.trace_meta(), **kwargs)

    async def aclose(self) -> None:
        await self.connection.aclose()


def _text(result: types.CallToolResult) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text").strip()


def _checked(result: types.CallToolResult | types.InputRequiredResult, schema: dict[str, Any]) -> dict[str, Any]:
    if isinstance(result, types.InputRequiredResult):
        return {"error": "fleet-ops asked for input again; call apply_change_plan for a new approval request"}
    if result.is_error:
        return {"error": _text(result) or "fleet-ops reported an error"}
    data = result.structured_content
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as e:
        return {"error": f"fleet-ops returned an unexpected result: {e.message}"}
    return dict(data)


def plan_ref(plan_id: str) -> str:
    """The short name the model uses for a plan: a hash of the signed plan_id."""
    return "plan-" + hashlib.sha256(plan_id.encode("utf-8")).hexdigest()[:8]


def _question(first: types.InputRequiredResult) -> str:
    ask = (first.input_requests or {}).get(APPROVAL_KEY)
    params = getattr(ask, "params", None)
    return getattr(params, "message", "") or "Apply this change?"


class Approvals:
    """create_change_plan and apply_change_plan, shared by both modes."""

    def __init__(self, writer: FleetWriter, policy: ApprovalPolicy | None = None) -> None:
        self.writer = writer
        self.policy = policy
        self.requested = 0  # approvals asked for (by a human or the policy)
        self.granted = 0

    async def create_change_plan(self, args: dict[str, Any], tool_context: ToolContext) -> dict[str, Any]:
        result = await self.writer.call("create_change_plan", args)
        out = _checked(result, PLAN_SCHEMA)
        if "error" in out:
            return out
        plan_id = out.pop("plan_id")
        ref = plan_ref(plan_id)
        tool_context.state[PLAN_PREFIX + ref] = plan_id
        return {"plan_ref": ref, **out}

    async def _finish(self, plan_id: str, request_state: str, approved: bool) -> dict[str, Any]:
        answer = (types.ElicitResult(action="accept", content={"approved": True}) if approved
                  else types.ElicitResult(action="decline"))
        second = await self.writer.call("apply_change_plan", {"plan_id": plan_id},
                                        input_responses={APPROVAL_KEY: answer}, request_state=request_state)
        out = _checked(second, APPLY_SCHEMA)
        if "error" in out and "expired" in out["error"]:
            out["hint"] = "the approval request expired; call apply_change_plan again to ask for a new one"
        return out

    async def apply_change_plan(self, ref: str, tool_context: ToolContext) -> dict[str, Any]:
        plan_id = tool_context.state.get(PLAN_PREFIX + ref)
        if not plan_id:
            return {"error": f"this session has no plan {ref!r}; pass the plan_ref create_change_plan returned"}
        key = STATE_PREFIX + (tool_context.function_call_id or ref)
        confirmation = tool_context.tool_confirmation
        if confirmation is None:
            first = await self.writer.call("apply_change_plan", {"plan_id": plan_id})
            if not isinstance(first, types.InputRequiredResult):
                # An invalid or expired plan_id fails here, before anyone is asked.
                return _checked(first, APPLY_SCHEMA)
            question = _question(first)
            self.requested += 1
            if self.policy is not None:
                decision = self.policy(plan_id, question)
                approved = bool(await decision) if inspect.isawaitable(decision) else bool(decision)
                self.granted += int(approved)
                return await self._finish(plan_id, first.request_state, approved)
            tool_context.state[key] = first.request_state
            tool_context.request_confirmation(hint=question, payload={"plan_ref": ref})
            # The pause is not a result for the model to summarize.
            tool_context.actions.skip_summarization = True
            return {"status": "waiting for approval", "question": question}

        request_state = tool_context.state.get(key)
        if not request_state:
            return {"error": "no approval request is pending for this call; call apply_change_plan again"}
        tool_context.state[key] = None
        approved = bool(confirmation.confirmed)
        self.granted += int(approved)
        logger.info("approval %s", "granted" if approved else "declined")
        return await self._finish(plan_id, request_state, approved)


def make_tools(approvals: Approvals) -> list[FunctionTool]:
    """The two write tools as ADK function tools."""

    async def create_change_plan(
        service: Literal["gemma-serve", "chat-api", "loadgen"],
        action: Literal["rollback", "scale", "set_env"],
        tool_context: ToolContext,
        target_revision: int | None = None,
        replicas: int | None = None,
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Plans one change to a fleet service and checks it with a server-side dry run.

        Nothing changes yet: the result has a short plan_ref, the diff, the preconditions
        and the dry-run outcome. Pass the plan_ref to apply_change_plan to apply it.

        Args:
          service: gemma-serve (the model server), chat-api or loadgen.
          action: rollback (to target_revision, default the previous revision),
            scale (to replicas) or set_env (the variables in env).
          target_revision: For rollback: the Deployment revision to return to.
          replicas: For scale: the new replica count.
          env: For set_env: variables to set, as name to value.
        """
        args = {"service": service, "action": action, "target_revision": target_revision,
                "replicas": replicas, "env": env}
        return await approvals.create_change_plan({k: v for k, v in args.items() if v is not None}, tool_context)

    async def apply_change_plan(plan_ref: str, tool_context: ToolContext) -> dict[str, Any]:
        """Applies a plan from create_change_plan, after a human approves it.

        fleet-ops asks for the approval; the change is applied only if the human
        accepts. The result says whether it was applied and the revision after.

        Args:
          plan_ref: The plan_ref returned by create_change_plan in this session.
        """
        return await approvals.apply_change_plan(plan_ref, tool_context)

    return [FunctionTool(create_change_plan), FunctionTool(apply_change_plan)]
