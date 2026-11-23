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

"""The approval tool against fleet-ops (fake backend) behind a local Gateway stand-in:
round one asks, round two applies; declines, expired approvals, the policy hook,
and the whole pause and resume through an ADK runner with a scripted model."""

import asyncio
import json
import re
from typing import Any

import pytest
from fleet_gateway import gateway  # noqa: F401  pylint: disable=unused-import
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.tool_confirmation import ToolConfirmation
from google.genai import types as genai_types
from mcp import types

from sre_agent import approvals
from sre_agent.config import Settings
from sre_agent.servers import McpConnection
from sre_agent.servers import TokenFileAuth


def run(coro):
    return asyncio.run(coro)


def writer_for(gw):
    settings = Settings(fleet_ops_url=gw["url"], fleet_ops_token_file=gw["token_file"])
    return approvals.FleetWriter(settings)


class FakeActions:
    skip_summarization = False


class FakeToolContext:
    """The parts of ADK's ToolContext the approval tool uses."""

    def __init__(self, call_id="call-1", confirmation=None, state=None):
        self.function_call_id = call_id
        self.tool_confirmation = confirmation
        self.state = state if state is not None else {}
        self.actions = FakeActions()
        self.requested = []

    def request_confirmation(self, *, hint=None, payload=None):
        self.requested.append({"hint": hint, "payload": payload})


NOOP_PLAN = {"service": "chat-api", "action": "scale", "replicas": 2}


def test_round_one_asks_and_round_two_applies(gateway):  # noqa: F811
    async def go():
        a = approvals.Approvals(writer_for(gateway))
        try:
            ctx = FakeToolContext()
            plan = await a.create_change_plan(NOOP_PLAN, ctx)
            assert plan["dry_run"]["ok"] and re.fullmatch(r"plan-[0-9a-f]{8}", plan["plan_ref"]), plan
            # The signed plan stays in the session; the model only sees the short ref.
            assert "plan_id" not in plan
            assert len(ctx.state[approvals.PLAN_PREFIX + plan["plan_ref"]]) > 100

            first = await a.apply_change_plan(plan["plan_ref"], ctx)
            assert first["status"] == "waiting for approval"
            assert ctx.requested and "replicas" in ctx.requested[0]["hint"]
            assert ctx.requested[0]["payload"] == {"plan_ref": plan["plan_ref"]}
            assert ctx.actions.skip_summarization is True
            state_key = approvals.STATE_PREFIX + "call-1"
            assert ctx.state[state_key]  # the signed requestState, kept in the session

            resumed = FakeToolContext(confirmation=ToolConfirmation(confirmed=True), state=ctx.state)
            second = await a.apply_change_plan(plan["plan_ref"], resumed)
            assert second["applied"] is True, second
            assert second["asked_by"] == "fleet-ops-write-local" and second["applied_by"] == "fleet-ops-write-local"
            assert ctx.state[state_key] is None
            assert (a.requested, a.granted) == (1, 1)

            # A second resume of the same call finds nothing pending.
            again = await a.apply_change_plan(plan["plan_ref"], resumed)
            assert "no approval request is pending" in again["error"]
        finally:
            await a.writer.aclose()

    run(go())


def test_writes_go_through_the_write_route(gateway):  # noqa: F811
    seen = gateway["seen"]
    routed = {(name, backend) for method, name, backend in seen if method == "tools/call"}
    if not routed:
        pytest.skip("runs after the round-trip test")
    assert ("create_change_plan", "write") in routed and ("apply_change_plan", "write") in routed
    assert all(backend == "read" for method, name, backend in seen if method != "tools/call")


def test_a_decline_applies_nothing(gateway):  # noqa: F811
    async def go():
        a = approvals.Approvals(writer_for(gateway))
        try:
            ctx = FakeToolContext(call_id="call-2")
            plan = await a.create_change_plan(NOOP_PLAN, ctx)
            await a.apply_change_plan(plan["plan_ref"], ctx)
            out = await a.apply_change_plan(
                plan["plan_ref"], FakeToolContext(call_id="call-2", confirmation=ToolConfirmation(confirmed=False),
                                                  state=ctx.state))
            assert out["applied"] is False and out["applied_by"] == ""
            assert (a.requested, a.granted) == (1, 0)
        finally:
            await a.writer.aclose()

    run(go())


def test_an_expired_approval_is_refused_with_a_hint(gateway):  # noqa: F811
    async def go():
        a = approvals.Approvals(writer_for(gateway))
        try:
            ctx = FakeToolContext()
            plan = await a.create_change_plan(NOOP_PLAN, ctx)
            plan_id = ctx.state[approvals.PLAN_PREFIX + plan["plan_ref"]]
            # The tool never shortens the approval window; this test asks fleet-ops directly.
            first = await a.writer.call("apply_change_plan", {"plan_id": plan_id, "approval_ttl_seconds": 1})
            assert isinstance(first, types.InputRequiredResult)
            await asyncio.sleep(2.2)
            out = await a._finish(plan_id, first.request_state, True)  # pylint: disable=protected-access
            assert "expired" in out["error"] and "again" in out["hint"]
        finally:
            await a.writer.aclose()

    run(go())


def test_invalid_plan_and_bad_token_fail_before_anyone_is_asked(gateway, tmp_path):  # noqa: F811
    async def go():
        a = approvals.Approvals(writer_for(gateway))
        try:
            ctx = FakeToolContext()
            out = await a.apply_change_plan("plan-00000000", ctx)
            assert "no plan 'plan-00000000'" in out["error"] and not ctx.requested
            # A ref whose stored plan fleet-ops rejects: still nobody is asked.
            ctx.state[approvals.PLAN_PREFIX + "plan-bogus"] = "not-a-plan"
            out = await a.apply_change_plan("plan-bogus", ctx)
            assert "plan_id is not valid" in out["error"] and not ctx.requested
        finally:
            await a.writer.aclose()
        bad = tmp_path / "token"
        bad.write_text("not-the-token")
        w = approvals.FleetWriter(Settings(fleet_ops_url=gateway["url"], fleet_ops_token_file=str(bad)))
        try:
            with pytest.raises(Exception):
                await approvals.Approvals(w).create_change_plan(NOOP_PLAN, FakeToolContext())
        finally:
            await w.aclose()

    run(go())


def test_the_policy_hook_answers_instead_of_a_human(gateway):  # noqa: F811
    async def go():
        asked = []

        async def policy(plan_id, question):
            asked.append((plan_id, question))
            return False  # outside T5 the benchmark declines

        a = approvals.Approvals(writer_for(gateway), policy=policy)
        try:
            ctx = FakeToolContext()
            plan = await a.create_change_plan(NOOP_PLAN, ctx)
            out = await a.apply_change_plan(plan["plan_ref"], ctx)
            assert out["applied"] is False and asked and not ctx.requested
            # The policy sees the signed plan, not the ref.
            assert asked[0][0] == ctx.state[approvals.PLAN_PREFIX + plan["plan_ref"]]
            a.policy = lambda plan_id, question: True
            out = await a.apply_change_plan(plan["plan_ref"], FakeToolContext(call_id="call-3", state=ctx.state))
            assert out["applied"] is True
            assert (a.requested, a.granted) == (2, 1)
        finally:
            await a.writer.aclose()

    run(go())


def test_the_agent_schemas_match_what_fleet_ops_publishes(gateway):  # noqa: F811
    async def go():
        # Straight to the write backend, which lists the write tools with their output schemas.
        conn = McpConnection("write", gateway["write_base"] + "/mcp", TokenFileAuth(gateway["token_file"]).headers)
        try:
            listed = {t.name: t.output_schema for t in (await conn.list_tools()).tools}
        finally:
            await conn.aclose()
        for name, ours in (("create_change_plan", approvals.PLAN_SCHEMA), ("apply_change_plan", approvals.APPLY_SCHEMA)):
            theirs = listed[name]
            assert set(ours["required"]) <= set(theirs["required"]), name
            for field, spec in ours["properties"].items():
                t_types = theirs["properties"][field].get("type")
                t_types = set(t_types if isinstance(t_types, list) else [t_types])
                o_types = set(spec["type"] if isinstance(spec["type"], list) else [spec["type"]])
                assert t_types <= o_types, (name, field, t_types, o_types)

    run(go())


# ---- the same round trip through ADK: the runner pauses for the confirmation and resumes


class ScriptedLlm(BaseLlm):
    """Plans a no-op change, applies it, then reports what apply_change_plan said."""

    model: str = "scripted"

    async def generate_content_async(self, llm_request, stream=False):
        responses = [p.function_response for c in llm_request.contents for p in (c.parts or [])
                     if p.function_response is not None]
        last = responses[-1] if responses else None
        if last is None:
            part = genai_types.Part(function_call=genai_types.FunctionCall(
                name="create_change_plan", args=NOOP_PLAN))
        elif last.name == "create_change_plan":
            part = genai_types.Part(function_call=genai_types.FunctionCall(
                name="apply_change_plan", args={"plan_ref": last.response["plan_ref"]}))
        else:
            part = genai_types.Part(text="result: " + json.dumps(last.response, sort_keys=True))
        yield LlmResponse(content=genai_types.Content(role="model", parts=[part]))


def _confirmation_calls(events):
    return [p.function_call for e in events for p in (e.content.parts if e.content else [])
            if p.function_call is not None and p.function_call.name == "adk_request_confirmation"]


@pytest.mark.parametrize("approve", [True, False])
def test_adk_pauses_for_the_human_and_resumes(gateway, approve):  # noqa: F811
    async def go():
        a = approvals.Approvals(writer_for(gateway))
        agent = LlmAgent(name="approver", model=ScriptedLlm(), instruction="test", tools=approvals.make_tools(a))
        runner = InMemoryRunner(agent=agent, app_name="approvals")
        session = await runner.session_service.create_session(app_name="approvals", user_id="u")
        try:
            first = [e async for e in runner.run_async(
                user_id="u", session_id=session.id,
                new_message=genai_types.Content(role="user", parts=[genai_types.Part(text="scale chat-api to 2")]))]
            asks = _confirmation_calls(first)
            assert len(asks) == 1, [e.content for e in first]
            planned = [p.function_response.response for e in first for p in (e.content.parts if e.content else [])
                       if p.function_response is not None and p.function_response.name == "create_change_plan"]
            assert planned and "plan_ref" in planned[0] and "plan_id" not in planned[0], planned
            hint = asks[0].args["toolConfirmation"]["hint"]
            assert "replicas" in hint
            # Nothing was applied yet, and the model didn't summarize the pause.
            assert not any(e.content and any(p.text for p in e.content.parts or []) for e in first)

            answer = genai_types.Content(role="user", parts=[genai_types.Part(function_response=genai_types.FunctionResponse(
                id=asks[0].id, name="adk_request_confirmation", response={"confirmed": approve}))])
            second = [e async for e in runner.run_async(user_id="u", session_id=session.id, new_message=answer)]
            texts = [p.text for e in second if e.content for p in e.content.parts or [] if p.text]
            assert texts and texts[-1].startswith("result: "), [e.content for e in second]
            result: dict[str, Any] = json.loads(texts[-1][len("result: "):])
            assert result["applied"] is approve
            assert (a.requested, a.granted) == (1, int(approve))
        finally:
            await a.writer.aclose()
            await runner.close()

    run(go())
