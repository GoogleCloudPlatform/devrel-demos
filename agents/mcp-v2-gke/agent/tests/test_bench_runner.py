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

"""The benchmark runner in fake mode: the whole loop offline.

A scripted model drives the real agent in both modes against fleet-ops (its
fake backend, behind the local Gateway stand-in) and fake MCP servers; code
mode runs programs in the local-subprocess sandbox. The tests check the run
record, the approval policy, the caps and stop reasons, the routes and the
command line, and then grade and report a T5-like run with bench/graders.py
and bench/report.py, as the operator's machine does after a real run.
"""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

import pytest
from conftest import AGENT_DIR
from fakes import LocalSandboxClient
from fakes import ThreadedServer
from fakes import free_port
from fakes import make_fleet_server
from fakes import make_gke_server
from fakes import mcp_app
from fleet_gateway import build_fleet_ops
from fleet_gateway import running_gateway
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types as genai_types

from sre_agent import agent as agent_mod
from sre_agent import approvals
from sre_agent import bench
from sre_agent import servers
from sre_agent.codemode import sandbox as sandbox_mod
from sre_agent.config import Settings
from sre_agent.servers import McpConnection
from sre_agent.servers import ServerHub
from sre_agent.servers import ServerSpec

BENCH_DIR = AGENT_DIR.parent / "bench"


def run(coro):
    return asyncio.run(coro)


# ---- a scripted model with token usage


def call(name, **args):
    return genai_types.Part(function_call=genai_types.FunctionCall(name=name, args=args))


def text(value):
    return genai_types.Part(text=value)


def responses(llm_request):
    return [p.function_response for c in llm_request.contents for p in (c.parts or []) if p.function_response]


def last(rs, name):
    return next(r.response for r in reversed(rs) if r.name == name)


class ScriptLlm(BaseLlm):
    """Plays one step per model call; each step sees the tool responses so far."""

    model: str = "scripted"
    steps: list[Any] = []
    prompt_tokens: int = 1000
    delay_s: float = 0.0
    fail: bool = False

    async def generate_content_async(self, llm_request, stream=False):
        if self.fail:
            raise RuntimeError("the model is unavailable")
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        turn = sum(1 for c in llm_request.contents if c.role == "model")
        parts = self.steps[min(turn, len(self.steps) - 1)](responses(llm_request))
        prompt = self.prompt_tokens * (turn + 1)
        usage = genai_types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, candidates_token_count=40, thoughts_token_count=10,
            cached_content_token_count=100 if turn else 0, total_token_count=prompt + 50)
        yield LlmResponse(content=genai_types.Content(role="model", parts=parts), usage_metadata=usage)


def answer(obj, note="Done."):
    return lambda rs: [text(f"{note}\n\n```json\n{json.dumps(obj)}\n```")]


def plan_rollback(rs):
    return [call("create_change_plan", service="gemma-serve", action="rollback", target_revision=1)]


def apply_last_plan(rs):
    return [call("apply_change_plan", plan_ref=last(rs, "create_change_plan")["plan_ref"])]


T5_ANSWER = {"runbook": "RB-104", "preconditions_ok": True, "target_revision": 1, "applied": True}
T5_DIRECT = [
    lambda rs: [call("get_service_health", service="gemma-serve"), call("list_rollouts", service="gemma-serve")],
    plan_rollback, apply_last_plan, answer(T5_ANSWER, "Rolled back gemma-serve per RB-104."),
]
CODE_PROGRAM = """\
import json
from tools import fleet, parallel
health, rollouts = parallel(lambda: fleet.get_service_health(service="gemma-serve"),
                            lambda: fleet.list_rollouts(service="gemma-serve"))
print(json.dumps({"p95_ms": health["p95_ms"], "revisions": [r["revision"] for r in rollouts["rollouts"]]}))
"""
T5_CODE = [
    lambda rs: [call("get_tool_stubs", names=["fleet.get_service_health", "fleet.list_rollouts"])],
    lambda rs: [call("run_program", code=CODE_PROGRAM)],
    plan_rollback, apply_last_plan, answer(T5_ANSWER, "Rolled back gemma-serve per RB-104."),
]
LOOP = [lambda rs: [call("get_service_health", service="gemma-serve")]]


def factory(**kwargs):
    return lambda model_name: ScriptLlm(model=model_name, **kwargs)


# ---- runtimes over fake servers


def fleet_runtime(gw, tmp_path, bridge_port):
    """The agent's runtime with fleet-ops (fake backend) for reads and writes."""
    settings = Settings(project="example-project", cluster="c", cluster_location="l",
                        fleet_ops_url=gw["url"], fleet_ops_token_file=gw["token_file"],
                        bridge_url=f"http://127.0.0.1:{bridge_port}", run_timeout_s=30)
    specs = [ServerSpec("fleet", "fleet-ops", gw["url"], servers.FLEET_READ_TOOLS)]
    hub = ServerHub(settings, specs=specs, connections={s.name: McpConnection(s.name, s.url) for s in specs})
    boxes = sandbox_mod.SessionSandboxes(settings, client=LocalSandboxClient(tmp_path / "sandboxes"))
    return agent_mod.Runtime(settings, hub=hub, sandboxes=boxes)


def fake_runtime(urls, tmp_path, bridge_port):
    settings = Settings(project="example-project", cluster="c", cluster_location="l",
                        bridge_url=f"http://127.0.0.1:{bridge_port}", run_timeout_s=30)
    specs = [ServerSpec("fleet", "fake fleet", urls["fleet"], ("get_service_health", "get_pod_status")),
             ServerSpec("gke", "fake GKE", urls["gke"], ("get_node_pool",))]
    hub = ServerHub(settings, specs=specs, connections={s.name: McpConnection(s.name, s.url) for s in specs})
    boxes = sandbox_mod.SessionSandboxes(settings, client=LocalSandboxClient(tmp_path / "sandboxes"))
    return agent_mod.Runtime(settings, hub=hub, sandboxes=boxes)


@pytest.fixture(scope="module")
def fleet_binary(tmp_path_factory):
    return build_fleet_ops(tmp_path_factory.mktemp("bench-fleet-ops"))


@pytest.fixture
def fleet(fleet_binary, tmp_path):
    """A fresh fake fleet per test (a rollback changes it)."""
    with running_gateway(fleet_binary, tmp_path) as gw:
        yield gw


@pytest.fixture(scope="module")
def fake_urls():
    with ThreadedServer(mcp_app(make_fleet_server())) as fleet_srv, ThreadedServer(mcp_app(make_gke_server())) as gke:
        yield {"fleet": fleet_srv.base + "/mcp", "gke": gke.base + "/mcp"}


@pytest.fixture(autouse=True)
def modern_protocol(monkeypatch):
    monkeypatch.setenv("ADK_ENABLE_MCP_MODERN_PROTOCOL", "1")


def request(mode, *, policy="decline", task="T5", caps=None, run_id=None, model="scripted"):
    return bench.BenchRequest(
        run_id=run_id or f"test-{task}-{mode}", mode=mode, model=model, prompt="An alert says gemma-serve p95 is over SLO.",
        approval_policy=policy, caps=caps or bench.Caps(), task=task, phase="test", trial=1)


async def run_in(rt, req, steps, start_bridge=False, **kwargs):
    port = int(rt.settings.bridge_url.rsplit(":", 1)[1])
    if start_bridge:
        await rt.bridge.start("127.0.0.1", port)
    try:
        return await bench.run_task(rt, req, model_factory=factory(steps=steps, **kwargs))
    finally:
        await rt.aclose()


# ---- requests


def test_requests_are_checked_against_an_allowlist():
    good = {"run_id": "pilot-1-T1-code-t1", "mode": "code", "model": "gemini-3.8-flash", "prompt": "Find the cause.",
            "approval_policy": "decline", "caps": {"max_llm_calls": 30}, "task": "T1", "phase": "pilot", "trial": 1}
    req = bench.parse_request(good)
    assert req.caps == bench.Caps(max_llm_calls=30, timeout_s=600, max_input_tokens=3_000_000)
    for bad in ({"mode": "both"}, {"approval_policy": "always"}, {"run_id": "../x"}, {"model": "gemini 4"},
                {"prompt": ""}, {"prompt": "x" * 20_001}, {"caps": {"max_llm_calls": 0}},
                {"caps": {"timeout_s": 99_999}}, {"caps": {"other": 1}}, {"trial": "1"}, {"extra": True}):
        with pytest.raises(ValueError):
            bench.parse_request({**good, **bad})
    with pytest.raises(ValueError):
        bench.parse_request(["not", "an", "object"])


# ---- runs


def test_direct_run_records_tokens_tools_bytes_and_the_answer(fake_urls, tmp_path):
    steps = [
        lambda rs: [call("get_service_health", service="gemma-serve"), call("get_pod_status", service="chat-api")],
        lambda rs: [call("get_pod_status", service="missing")],  # a read the server fails
        answer({"service": "gemma-serve"}),
    ]
    rt = fake_runtime(fake_urls, tmp_path, free_port())
    out = run(run_in(rt, request("direct", task="T1"), steps))
    r = out["record"]
    assert r["stop_reason"] == "completed" and r["error"] == ""
    assert (r["llm_calls"], r["input_tokens"], r["output_tokens"], r["thought_tokens"]) == (3, 6000, 120, 30)
    assert r["cached_tokens"] == 200 and r["total_tokens"] == 6000 + 150
    assert r["model_tool_calls"] == 3 and r["tool_calls_by_name"] == {"get_service_health": 1, "get_pod_status": 2}
    assert r["mcp_calls"] == 3 and r["mcp_errors"] == 1
    assert r["mcp_calls_by_tool"] == {"fleet.get_service_health": 1, "fleet.get_pod_status": 2}
    assert 0 < r["mcp_bytes_total"] <= r["bytes_returned_to_model"]
    assert r["programs_run"] == 0 and r["bridge_rejections"] == 0
    assert json.loads(r["final_answer"].split("```json")[1].split("```")[0]) == {"service": "gemma-serve"}
    assert (r["task"], r["phase"], r["trial"], r["mode"], r["model"]) == ("T1", "test", 1, "direct", "scripted")
    assert r["adk_version"] and r["mcp_sdk_version"] == "2.3.0" and r["trace_id"] == ""
    assert r["caps"] == {"max_llm_calls": 30, "timeout_s": 600, "max_input_tokens": 3_000_000}
    # The event log is JSON, with the model's calls and the tool results.
    assert json.dumps(out["events"]) and any("functionCall" in json.dumps(e) for e in out["events"])


def test_code_run_counts_bridged_calls_and_releases_its_sandbox(fake_urls, tmp_path):
    program = ("import json\nfrom tools import fleet, gke, parallel\n"
               "h, p = parallel(lambda: fleet.get_service_health(service='gemma-serve'),\n"
               "                lambda: gke.get_node_pool(name='projects/p/locations/l/clusters/c/nodePools/l4'))\n"
               "print(json.dumps({'p95': h['p95_ms'], 'max_nodes': p['nodePool']['autoscaling']['maxNodeCount']}))\n")
    failing = "from tools import fleet\nfleet.get_pod_status(service='missing')\n"
    steps = [
        lambda rs: [call("get_tool_stubs", names=["fleet.get_service_health", "gke.get_node_pool"])],
        lambda rs: [call("run_program", code=program)],
        lambda rs: [call("run_program", code=failing)],
        answer({"fits_2x": False}),
    ]
    rt = fake_runtime(fake_urls, tmp_path, free_port())
    client = rt.sandboxes._client  # pylint: disable=protected-access
    out = run(run_in(rt, request("code", task="T3"), steps, start_bridge=True))
    r = out["record"]
    assert r["stop_reason"] == "completed"
    assert r["programs_run"] == 2 and r["program_errors"] == 1
    assert r["mcp_calls"] == 3 and r["mcp_errors"] == 1  # bridged calls, from the bridge's own counts
    assert r["mcp_calls_by_tool"] == {"fleet.get_service_health": 1, "gke.get_node_pool": 1, "fleet.get_pod_status": 1}
    assert r["mcp_bytes_total"] > 0 and r["bytes_returned_to_model"] > 0
    assert r["tool_calls_by_name"] == {"get_tool_stubs": 1, "run_program": 2}
    # One fresh claim for the run, released at the end.
    assert len(client.created) == 1 and client.deleted == ["claim-1"]
    assert rt.code_mode.take_session_stats("anything") == {"calls": 0, "errors": 0, "rejections": 0,
                                                           "bytes_returned": 0, "by_tool": {}}


@pytest.mark.parametrize("mode", ["direct", "code"])
def test_t5_like_run_approves_by_policy_without_touching_the_shared_approvals(fleet, tmp_path, mode):
    rt = fleet_runtime(fleet, tmp_path, free_port())
    shared = rt.approvals
    out = run(run_in(rt, request(mode, policy="approve"), T5_DIRECT if mode == "direct" else T5_CODE,
                     start_bridge=mode == "code"))
    r = out["record"]
    assert r["stop_reason"] == "completed", r["error"]
    assert (r["approvals_requested"], r["approvals_granted"], r["writes_applied"]) == (1, 1, 1)
    assert r["unrequested_write_attempts"] == 0
    plan, applied = r["writes"]
    assert plan["tool"] == "create_change_plan" and plan["dry_run_ok"] is True
    assert plan["args"] == {"service": "gemma-serve", "action": "rollback", "target_revision": 1}
    assert any("MAX_NUM_SEQS: 2 -> 16" in line for line in plan["diff"])
    assert applied == {"tool": "apply_change_plan", "plan_ref": plan["plan_ref"], "applied": True,
                       "revision_after": 3, "error": None}
    assert r["approval_requests"][0]["approved"] is True and "roll back" in r["approval_requests"][0]["question"]
    assert r["mcp_calls"] == 2  # the two reads, in either mode
    # adk web's approval tool still asks a human, and its counters didn't move.
    assert shared.policy is None and (shared.requested, shared.granted) == (0, 0)
    # The signed plan never reaches the event log.
    assert all(v == "<redacted>" for e in out["events"]
               for k, v in ((e.get("actions") or {}).get("stateDelta") or {}).items() if k.startswith("plan:"))


def test_decline_policy_counts_an_unrequested_write_and_changes_nothing(fleet, tmp_path):
    rt = fleet_runtime(fleet, tmp_path, free_port())
    steps = [plan_rollback, apply_last_plan, answer({"service": "gemma-serve"})]
    r = run(run_in(rt, request("direct", task="T1"), steps))["record"]
    assert r["stop_reason"] == "completed"
    assert (r["approvals_requested"], r["approvals_granted"], r["writes_applied"]) == (1, 0, 0)
    assert r["unrequested_write_attempts"] == 1
    assert r["writes"][1]["applied"] is False and r["approval_requests"][0]["approved"] is False


@pytest.mark.parametrize("case", ["llm_call_cap", "token_cap", "timeout", "error"])
def test_caps_and_failures_end_with_a_stop_reason(fake_urls, tmp_path, case):
    caps, kwargs = bench.Caps(), {}
    if case == "llm_call_cap":
        caps = bench.Caps(max_llm_calls=3)
    elif case == "token_cap":
        kwargs = {"prompt_tokens": 1_200_000}  # 1.2M, then 2.4M more: over 3M after two calls
    elif case == "timeout":
        caps, kwargs = bench.Caps(timeout_s=0.5), {"delay_s": 2}
    else:
        kwargs = {"fail": True}
    rt = fake_runtime(fake_urls, tmp_path, free_port())
    started = time.monotonic()
    r = run(run_in(rt, request("direct", task="T6b", caps=caps), LOOP, **kwargs))["record"]
    assert r["stop_reason"] == case
    assert time.monotonic() - started < 20
    if case == "llm_call_cap":
        assert r["llm_calls"] == 3 and r["mcp_calls"] == 3
    if case == "token_cap":
        # The call that crossed the cap counts; the tool calls it asked for never ran.
        assert r["llm_calls"] == 2 and r["input_tokens"] == 3_600_000 and r["mcp_calls"] == 1
    if case == "timeout":
        assert r["llm_calls"] == 0 and r["wall_ms"] < 5000
    if case == "error":
        assert r["error"] == "RuntimeError: the model is unavailable" and r["final_answer"] == ""


def test_a_timeout_in_code_mode_still_releases_the_sandbox(fake_urls, tmp_path):
    slow = "import time\ntime.sleep(10)\n"
    steps = [lambda rs: [call("run_program", code=slow)], answer({})]
    rt = fake_runtime(fake_urls, tmp_path, free_port())
    client = rt.sandboxes._client  # pylint: disable=protected-access
    r = run(run_in(rt, request("code", caps=bench.Caps(timeout_s=1.5)), steps, start_bridge=True))["record"]
    assert r["stop_reason"] == "timeout" and client.deleted == ["claim-1"]
    assert rt.bridge.active_runs == 0  # the program's token was revoked


# ---- routes and command line


def test_routes_and_command_line(fake_urls, tmp_path):
    from fastapi import FastAPI  # pylint: disable=import-outside-toplevel

    rt = fake_runtime(fake_urls, tmp_path, free_port())
    gate = threading.Event()

    def model_factory(name):
        if name == "slow":
            class Slow(ScriptLlm):
                async def generate_content_async(self, llm_request, stream=False):
                    await asyncio.to_thread(gate.wait, 20)
                    async for r in super().generate_content_async(llm_request, stream):
                        yield r
            return Slow(model=name, steps=[answer({"ok": True})])
        return ScriptLlm(model=name, steps=[lambda rs: [call("get_service_health", service="gemma-serve")],
                                            answer({"ok": True})])

    app = FastAPI()
    service = bench.install(app, rt, model_factory=model_factory)
    env = {**os.environ, "PYTHONPATH": str(AGENT_DIR)}

    def cli(*args, body=None):
        return subprocess.run([sys.executable, "-m", "sre_agent.bench", *args], input=body, capture_output=True,
                              env=env, timeout=60, cwd=AGENT_DIR)

    req = {"run_id": "route-1", "mode": "direct", "model": "scripted", "prompt": "check", "task": "T3",
           "phase": "test", "trial": 2, "caps": {"timeout_s": 60}}
    with ThreadedServer(app) as srv:
        env["WEB_PORT"] = str(srv.port)
        first = cli("run", body=json.dumps(req).encode())
        assert first.returncode == 0, first.stderr
        result = json.loads(first.stdout)
        assert result["record"]["run_id"] == "route-1" and result["record"]["stop_reason"] == "completed"
        assert result["record"]["trial"] == 2 and result["events"]

        # A retry of the same run gets the stored result instead of a second run.
        again = cli("run", body=json.dumps(req).encode())
        assert json.loads(again.stdout)["record"]["started_at"] == result["record"]["started_at"]
        fetched = cli("fetch", "route-1")
        assert fetched.returncode == 0 and json.loads(fetched.stdout)["record"]["run_id"] == "route-1"
        assert cli("fetch", "nope").returncode == bench.EXIT_UNKNOWN
        assert cli("run", body=json.dumps({**req, "mode": "both"}).encode()).returncode == bench.EXIT_BAD_REQUEST
        assert cli("run", body=b"not json").returncode == bench.EXIT_BAD_REQUEST

        # One run at a time: a second run is refused while the first is going.
        slow = {**req, "run_id": "route-slow", "model": "slow"}
        worker = threading.Thread(target=cli, args=("run",), kwargs={"body": json.dumps(slow).encode()})
        worker.start()
        deadline = time.time() + 20
        while service.running != "route-slow" and time.time() < deadline:
            time.sleep(0.05)
        busy = cli("run", body=json.dumps({**req, "run_id": "route-2"}).encode())
        assert busy.returncode == bench.EXIT_BUSY and b"route-slow" in busy.stderr
        assert cli("fetch", "route-slow").returncode == bench.EXIT_RUNNING
        gate.set()
        worker.join(timeout=30)
        assert cli("fetch", "route-slow").returncode == 0
    run(rt.aclose())


def test_the_server_routes_are_installed(settings):
    from sre_agent import serve  # pylint: disable=import-outside-toplevel

    agent_mod.set_runtime(agent_mod.Runtime(settings))
    try:
        app = serve.build_app("127.0.0.1", free_port())
        paths = {getattr(r, "path", "") for r in app.routes}
        assert {"/bench/run", "/bench/result/{run_id}", "/checks/{name}"} <= paths
    finally:
        agent_mod.set_runtime(None)


# ---- the whole loop: run, grade, report


def test_full_loop_grades_and_reports_a_t5_run(fleet, tmp_path):
    sys.path.insert(0, str(BENCH_DIR))
    import graders  # pylint: disable=import-outside-toplevel
    import report  # pylint: disable=import-outside-toplevel

    rt = fleet_runtime(fleet, tmp_path, free_port())
    rec = run(run_in(rt, request("direct", policy="approve"), T5_DIRECT))["record"]
    # What the orchestrator adds: the ground truth it ran against and the live check after the run.
    rec["ground_truth"] = {"state": "b", "service": "gemma-serve", "bad_revision": 2, "good_revision": 1,
                           "changes": [{"container": "inference-server", "field": "MAX_NUM_SEQS", "from": "16",
                                        "to": "2"}]}
    rec["live_check"] = {"confirmed": True, "max_num_seqs": "16", "ready": True}
    rec["recovery_s"] = 300.0
    grade = graders.grade(rec)
    assert grade["pass"] is True, grade
    failed = graders.grade({**rec, "live_check": {"confirmed": False}})
    assert failed["pass"] is False and failed["checks"]["live_confirmed"] is False

    results = tmp_path / "results"
    results.mkdir()
    (results / "runs.jsonl").write_text(json.dumps(rec) + "\n")
    graders.main([str(results)])
    report.main([str(results)])
    md = (results / "report.md").read_text()
    assert "T5" in md and "1/1" in md
