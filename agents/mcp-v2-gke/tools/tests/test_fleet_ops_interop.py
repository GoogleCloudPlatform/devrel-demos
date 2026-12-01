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

"""Interop tests: the MCP Python SDK against the fleet-ops Go server.

Builds fleet-ops with its test-only fake backend (go build -tags fakebackend:
fake Kubernetes objects, canned PromQL answers and a static test token), starts
it in write mode on a local port and talks to it with the pinned Python client.
Nothing here talks to a cluster or to Google Cloud. Skipped when Go is missing.
"""
import asyncio
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request

import httpx2
import jsonschema
import pytest
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client

HERE = os.path.dirname(os.path.abspath(__file__))
FLEET_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "fleet"))
TOKEN = "local-test-token"  # the fake backend's static token (internal/fakes)
POD = "fleet-ops-local"
VERSION = "2026-07-28"  # fleet-ops' own protocol revision
READ_TOOLS = {"get_service_health", "list_rollouts", "get_pod_status"}
WRITE_TOOLS = {"create_change_plan", "apply_change_plan"}
APPROVE = {"approve": types.ElicitResult(action="accept", content={"approved": True})}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def url(tmp_path_factory):
    go = shutil.which("go")
    if not go:
        pytest.skip("go not found")
    tmp = tmp_path_factory.mktemp("fleet-ops")
    binary = str(tmp / "fleet-ops")
    subprocess.run([go, "build", "-tags", "fakebackend", "-o", binary, "./cmd/fleet-ops"], cwd=FLEET_DIR, check=True)
    key = tmp / "hmac-key"
    key.write_text(secrets.token_urlsafe(32))
    key.chmod(0o600)
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["POD_NAME"] = POD
    log = open(tmp / "server.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [binary, "--mode=write", f"--addr=127.0.0.1:{port}", "--fake-backend", f"--hmac-key-file={key}"],
        stdout=log, stderr=subprocess.STDOUT, env=env)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 30
        while True:
            try:
                with urllib.request.urlopen(base + "/healthz", timeout=2) as resp:
                    if resp.status == 200:
                        break
            except (urllib.error.URLError, ConnectionError):
                pass
            if proc.poll() is not None or time.time() > deadline:
                log.flush()
                pytest.fail("fleet-ops did not start:\n" + (tmp / "server.log").read_text())
            time.sleep(0.2)
        yield base + "/mcp"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@contextlib.asynccontextmanager
async def connect(url, mode, token=TOKEN, **kwargs):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(30.0)) as http:
        async with Client(streamable_http_client(url, http_client=http), mode=mode, **kwargs) as client:
            yield client


def run(coro):
    return asyncio.run(coro)


async def plan_noop(client):
    """A plan that scales chat-api to the two replicas it has: nothing changes."""
    r = await client.call_tool("create_change_plan", {"service": "chat-api", "action": "scale", "replicas": 2})
    assert not r.is_error, r.content
    assert r.structured_content["dry_run"]["ok"], r.structured_content
    assert "no change" in r.structured_content["summary"]
    return r.structured_content["plan_id"]


def text(result):
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


def tamper(handle):
    """Change one character in the middle of the signature."""
    dot = handle.rindex(".")
    i = dot + (len(handle) - dot) // 2
    return handle[:i] + ("B" if handle[i] == "A" else "A") + handle[i + 1:]


def test_pinned_and_auto_negotiate_2026_07_28(url):
    async def go():
        for mode in (VERSION, "auto"):
            async with connect(url, mode) as client:
                assert client.protocol_version == VERSION, mode
                # A real round trip, checked against the revision's wire schema.
                tools = await client.list_tools()
                assert {t.name for t in tools.tools} == READ_TOOLS | WRITE_TOOLS
    run(go())


def test_tools_list_has_output_schemas_annotations_and_ttl(url):
    async def go():
        async with connect(url, VERSION) as client:
            res = await client.list_tools()
            assert res.ttl_ms == 300000
            assert res.cache_scope == "public"
            by_name = {t.name: t for t in res.tools}
            for t in res.tools:
                assert t.output_schema and t.output_schema.get("type") == "object", t.name
                assert t.annotations is not None, t.name
            for name in READ_TOOLS:
                a = by_name[name].annotations
                assert (a.read_only_hint, a.idempotent_hint, a.open_world_hint) == (True, True, False), name
            plan = by_name["create_change_plan"].annotations
            assert (plan.read_only_hint, plan.idempotent_hint, plan.destructive_hint) == (False, True, False)
            apply = by_name["apply_change_plan"].annotations
            assert (apply.read_only_hint, apply.destructive_hint) == (False, True)
            assert by_name["get_service_health"].input_schema["properties"]["service"]["enum"] == [
                "chat-api", "gemma-serve", "loadgen"]
    run(go())


def test_read_calls_return_structured_content_that_matches_the_output_schema(url):
    async def go():
        async with connect(url, VERSION) as client:
            schemas = {t.name: t.output_schema for t in (await client.list_tools()).tools}
            calls = [
                ("get_service_health", {"service": "gemma-serve"}),
                ("list_rollouts", {"service": "gemma-serve", "limit": 5}),
                ("get_pod_status", {"service": "chat-api"}),
            ]
            out = {}
            for name, args in calls:
                r = await client.call_tool(name, args)
                assert not r.is_error, text(r)
                jsonschema.validate(r.structured_content, schemas[name])
                out[name] = r.structured_content
            health = out["get_service_health"]
            assert health["p95_ms"] == 9900 and health["slo"] == {"target_p95_ms": 5000, "status": "breach"}
            assert health["served_by"] == POD
            assert out["list_rollouts"]["rollouts"][0]["env"]["MAX_NUM_SEQS"] in ("2", "16")
            assert {p["last_termination"]["reason"] for p in out["get_pod_status"]["pods"] if p["last_termination"]} == {"OOMKilled"}
    run(go())


def test_mrtr_round_one_asks_and_round_two_applies(url):
    async def go():
        async with connect(url, VERSION) as client:
            plan_id = await plan_noop(client)
            first = await client.session.call_tool("apply_change_plan", {"plan_id": plan_id}, allow_input_required=True)
            assert isinstance(first, types.InputRequiredResult), first
            assert first.request_state
            ask = first.input_requests["approve"]
            assert ask.method == "elicitation/create"
            assert "replicas" in ask.params.message
            assert ask.params.requested_schema["properties"]["approved"]["type"] == "boolean"

            second = await client.session.call_tool(
                "apply_change_plan", {"plan_id": plan_id}, input_responses=APPROVE,
                request_state=first.request_state, allow_input_required=True)
            assert isinstance(second, types.CallToolResult), second
            assert not second.is_error, text(second)
            out = second.structured_content
            assert out["applied"] is True and out["asked_by"] == POD and out["applied_by"] == POD

            # A decline applies nothing and is not an error.
            first = await client.session.call_tool("apply_change_plan", {"plan_id": plan_id}, allow_input_required=True)
            declined = await client.session.call_tool(
                "apply_change_plan", {"plan_id": plan_id},
                input_responses={"approve": types.ElicitResult(action="decline")},
                request_state=first.request_state, allow_input_required=True)
            assert not declined.is_error and declined.structured_content["applied"] is False
    run(go())


def test_the_sdk_drives_the_approval_with_an_elicitation_callback(url):
    asked = []

    async def approve(context, params):
        asked.append(params.message)
        return types.ElicitResult(action="accept", content={"approved": True})

    async def go():
        async with connect(url, VERSION, elicitation_callback=approve) as client:
            r = await client.call_tool("create_change_plan", {"service": "gemma-serve", "action": "rollback"})
            plan = r.structured_content
            assert plan["dry_run"]["ok"] and "env MAX_NUM_SEQS: 2 -> 16" in plan["diff"], plan
            r = await client.call_tool("apply_change_plan", {"plan_id": plan["plan_id"]})
            assert not r.is_error, text(r)
            assert r.structured_content["applied"] is True
            assert r.structured_content["revision_after"] == 3
            assert len(asked) == 1 and "MAX_NUM_SEQS: 2 -> 16" in asked[0]
    run(go())


def test_tampered_and_expired_states_are_refused(url):
    async def go():
        async with connect(url, VERSION) as client:
            plan_id = await plan_noop(client)
            first = await client.session.call_tool("apply_change_plan", {"plan_id": plan_id}, allow_input_required=True)
            r = await client.session.call_tool(
                "apply_change_plan", {"plan_id": plan_id}, input_responses=APPROVE,
                request_state=tamper(first.request_state), allow_input_required=True)
            assert r.is_error and "requestState is not valid" in text(r), text(r)

            r = await client.session.call_tool("apply_change_plan", {"plan_id": tamper(plan_id)}, allow_input_required=True)
            assert r.is_error and "plan_id is not valid" in text(r), text(r)

            args = {"plan_id": plan_id, "approval_ttl_seconds": 1}
            first = await client.session.call_tool("apply_change_plan", args, allow_input_required=True)
            await asyncio.sleep(2.2)
            r = await client.session.call_tool(
                "apply_change_plan", args, input_responses=APPROVE,
                request_state=first.request_state, allow_input_required=True)
            assert r.is_error and "requestState expired" in text(r), text(r)
    run(go())


def raw_call(url, name, arguments, headers):
    body = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {
            "name": name, "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": VERSION,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    base = {
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "Mcp-Protocol-Version": VERSION, "Mcp-Method": "tools/call", "Mcp-Name": name,
    }
    return httpx2.post(url, json=body, headers={**base, **headers}, timeout=30)


def test_write_calls_without_a_valid_token_get_401(url):
    args = {"service": "chat-api", "action": "scale", "replicas": 2}
    for headers in ({}, {"Authorization": "Bearer not-the-token"}, {"Authorization": "Basic Zm9vOmJhcg=="}):
        resp = raw_call(url, "create_change_plan", args, headers)
        assert resp.status_code == 401, (headers, resp.status_code, resp.text)
        assert resp.headers["X-Served-By"] == POD
        assert "Mcp-Session-Id" not in resp.headers
    resp = raw_call(url, "create_change_plan", args, {"Authorization": f"Bearer {TOKEN}"})
    assert resp.status_code == 200 and "Mcp-Session-Id" not in resp.headers


def test_mcp_name_that_differs_from_the_body_is_rejected(url):
    resp = raw_call(url, "get_pod_status", {"service": "chat-api"},
                    {"Authorization": f"Bearer {TOKEN}", "Mcp-Name": "apply_change_plan"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == -32020
