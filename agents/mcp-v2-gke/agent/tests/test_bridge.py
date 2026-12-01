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

"""Tool bridge: run tokens, the read allowlist, the call budget, and a round trip
from a program through the bridge to MCP servers and back."""

import asyncio
import importlib.util
import json
import os
import pathlib
import secrets
import threading
import time
import types

import httpx2
import pytest
from fakes import LocalSandboxClient
from fakes import ThreadedServer
from fakes import free_port
from fakes import make_fleet_server
from fakes import make_gke_server
from fakes import mcp_app

from sre_agent.codemode import sandbox as sandbox_mod
from sre_agent.codemode import tools as codemode_tools
from sre_agent.codemode.bridge import Bridge
from sre_agent.config import Settings
from sre_agent.servers import McpConnection
from sre_agent.servers import ServerHub
from sre_agent.servers import ServerSpec

ALLOW = frozenset({("fleet", "get_service_health"), ("fleet", "get_pod_status")})


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def run(coro):
    return asyncio.run(coro)


async def post(url, token=None, body=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(timeout=10) as http:
        return await http.post(url + "/call", headers=headers,
                               json=body if body is not None else {"server": "fleet", "tool": "get_pod_status",
                                                                     "args": {"service": "chat-api"}})


def test_token_allowlist_and_budget():
    calls = []

    async def caller(server, tool, args):
        calls.append((server, tool, args))
        return {"ok": True, "tool": tool}

    async def go():
        clock = Clock()
        bridge = Bridge(caller, clock=clock)
        port = free_port()
        await bridge.start("127.0.0.1", port)
        url = f"http://127.0.0.1:{port}"
        try:
            # No token, a made-up token, and the wrong scheme are all refused.
            assert (await post(url)).status_code == 401
            assert (await post(url, "made-up")).status_code == 401
            async with httpx2.AsyncClient() as http:
                r = await http.post(url + "/call", headers={"Authorization": "Basic Zm9vOmJhcg=="}, json={})
                assert r.status_code == 401

            run_, token = bridge.open_run(ALLOW, budget=2, ttl_s=60)
            r = await post(url, token)
            assert r.status_code == 200 and r.json() == {"ok": True, "result": {"ok": True, "tool": "get_pod_status"}}

            # A tool off the read allowlist: refused, and the server never sees it.
            r = await post(url, token, {"server": "fleet", "tool": "apply_change_plan", "args": {"plan_id": "x"}})
            assert r.status_code == 403 and "allowlist" in r.json()["error"]
            assert all(c[1] != "apply_change_plan" for c in calls)
            # Malformed bodies.
            assert (await post(url, token, {"tool": "x"})).status_code == 400

            # The budget: the second call is the last one.
            assert (await post(url, token)).status_code == 200
            r = await post(url, token)
            assert r.status_code == 429 and "budget" in r.json()["error"]
            assert run_.stats.calls == 2 and run_.stats.rejections == 2

            # After the deadline the token stops working.
            run2, token2 = bridge.open_run(ALLOW, budget=10, ttl_s=30)
            assert (await post(url, token2)).status_code == 200
            clock.now += 31
            r = await post(url, token2)
            assert r.status_code == 401 and "expired" in r.json()["error"]

            # A closed run's token is unknown.
            run3, token3 = bridge.open_run(ALLOW, budget=10, ttl_s=30)
            stats = bridge.close_run(run3)
            assert stats.calls == 0
            assert (await post(url, token3)).status_code == 401
            assert bridge.active_runs == 2  # run_ and run2 are still registered until closed
        finally:
            await bridge.stop()

    run(go())


def test_tokens_are_not_stored_in_clear():
    async def caller(server, tool, args):
        return {}

    bridge = Bridge(caller)
    run_, token = bridge.open_run(ALLOW)
    assert token not in repr(bridge._runs) and run_.token_hash != token  # pylint: disable=protected-access
    assert len(token) >= 40


def _fresh_runtime():
    """A private copy of the sandbox runtime module, so tests can patch it."""
    path = pathlib.Path(codemode_tools.__file__).parent / "runtime" / "_bridge.py"
    spec = importlib.util.spec_from_file_location(f"_bridge_copy_{secrets.token_hex(4)}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_runtime_reads_the_token_file_once_across_threads(tmp_path, monkeypatch):
    """parallel() makes a program's first calls from several threads. A thread that
    starts after another deleted bridge.json, but before it cached the config,
    must wait for that config instead of opening the deleted file."""
    mod = _fresh_runtime()
    conf = tmp_path / "bridge.json"
    conf.write_text(json.dumps({"url": "http://127.0.0.1:9/", "token": "t"}))
    monkeypatch.delenv("BRIDGE_URL", raising=False)
    monkeypatch.delenv("BRIDGE_TOKEN", raising=False)
    monkeypatch.setenv("BRIDGE_CONFIG", str(conf))

    def slow_remove(path):
        os.remove(path)
        time.sleep(0.3)  # widen the gap between deleting the file and caching the config

    mod.os = types.SimpleNamespace(environ=os.environ, path=os.path, getcwd=os.getcwd, remove=slow_remove)
    results, errors = [], []

    def worker():
        try:
            results.append(mod._config())  # pylint: disable=protected-access
        except Exception as e:  # pylint: disable=broad-exception-caught
            errors.append(e)

    first = threading.Thread(target=worker)
    first.start()
    deadline = time.monotonic() + 5
    while conf.exists() and time.monotonic() < deadline:
        time.sleep(0.005)
    second = threading.Thread(target=worker)
    second.start()
    first.join()
    second.join()
    assert not errors, errors
    assert results == [("http://127.0.0.1:9", "t")] * 2


@pytest.fixture(scope="module")
def fake_servers():
    with ThreadedServer(mcp_app(make_fleet_server())) as fleet, ThreadedServer(mcp_app(make_gke_server())) as gke:
        yield {"fleet": fleet.base + "/mcp", "gke": gke.base + "/mcp"}


def make_hub(urls, settings):
    specs = [
        ServerSpec("fleet", "fake fleet", urls["fleet"], ("get_service_health", "get_pod_status")),
        ServerSpec("gke", "fake GKE", urls["gke"], ("get_node_pool",)),
    ]
    conns = {s.name: McpConnection(s.name, s.url) for s in specs}
    return ServerHub(settings, specs=specs, connections=conns)


PROGRAM = '''
import json
from tools import fleet, gke, parallel, ToolError
from tools import _bridge

health, pods = parallel(lambda: fleet.get_service_health(service="gemma-serve"),
                        lambda: fleet.get_pod_status(service="chat-api"))
pool = gke.get_node_pool(name="projects/p/locations/l/clusters/c/nodePools/l4")
errors = []
try:
    fleet.get_pod_status(service="missing")
except ToolError as e:
    errors.append(e.message)
try:
    _bridge.call("fleet", "apply_change_plan", {"plan_id": "x"})
except ToolError as e:
    errors.append(e.message)
oom = [p["name"] for p in pods["pods"] if p["last_termination_reason"] == "OOMKilled"]
kept = parallel(lambda: fleet.get_pod_status(service="missing"),
                lambda: fleet.get_service_health(service="chat-api"), return_exceptions=True)
print(json.dumps({"p95": health["p95_ms"], "oom": oom, "max_nodes": pool["nodePool"]["autoscaling"]["maxNodeCount"],
                  "errors": errors, "kept": [type(kept[0]).__name__, kept[1]["p95_ms"]]}))
'''


def test_program_round_trip_through_the_bridge(fake_servers, tmp_path):
    async def go():
        port = free_port()
        settings = Settings(project="example-project", bridge_url=f"http://127.0.0.1:{port}", run_timeout_s=30)
        hub = make_hub(fake_servers, settings)
        bridge = Bridge(hub.call_read, url=settings.bridge_url)
        client = LocalSandboxClient(tmp_path)
        sandboxes = sandbox_mod.SessionSandboxes(settings, client=client)
        cm = codemode_tools.CodeMode(settings, hub, bridge, sandboxes)
        await bridge.start("127.0.0.1", port)
        try:
            stubs = await cm.get_tool_stubs(["fleet.get_pod_status", "get_node_pool", "fleet.nope"], "s1")
            assert "def get_pod_status(*, service: str)" in stubs["stubs"]
            assert "def get_node_pool(*, name: str)" in stubs["stubs"]
            assert stubs["unknown"] == ["fleet.nope"]
            index = await cm.index_text("s1")
            assert "fleet.get_service_health(service): " in index and "apply_change_plan" not in index

            out = await cm.run_program(PROGRAM, "s1")
            assert out["exit_code"] == 0, out
            data = json.loads(out["stdout"])
            assert data["p95"] == 9900.0 and data["oom"] == ["chat-api-a"] and data["max_nodes"] == 1
            assert "no such service" in data["errors"][0]
            assert "not on the read allowlist" in data["errors"][1]
            # return_exceptions=True: the failed call's ToolError in its place, the other result kept.
            assert data["kept"] == ["ToolError", 120.0]
            assert out["tool_calls"] == 6 and out["tool_errors"] == 2 and out["refused_calls"] == 1

            # The run's directory and its token file are gone afterwards; the stubs stay.
            root = client.sandboxes["claim-1"].root
            assert not (root / "runs").exists() or not any((root / "runs").iterdir())
            assert (root / "tools" / "fleet.py").exists()

            # A second run in the same session reuses the sandbox and the stubs.
            writes = len(client.sandboxes["claim-1"].files.writes)
            out = await cm.run_program("print('hi')", "s1")
            assert out["stdout"].strip() == "hi" and out["tool_calls"] == 0
            assert len(client.created) == 1
            assert len(client.sandboxes["claim-1"].files.writes) == writes + 2  # main.py and bridge.json only

            # A failing program reports its exit code and the end of stderr.
            out = await cm.run_program("raise SystemExit('boom')", "s1")
            assert out["exit_code"] == 1 and "boom" in out["stderr_tail"]
            assert bridge.active_runs == 0
        finally:
            await bridge.stop()
            await hub.aclose()

    run(go())


def test_stdout_is_clipped(fake_servers, tmp_path):
    async def go():
        port = free_port()
        settings = Settings(bridge_url=f"http://127.0.0.1:{port}", stdout_limit=100)
        hub = make_hub(fake_servers, settings)
        bridge = Bridge(hub.call_read)
        cm = codemode_tools.CodeMode(settings, hub, bridge,
                                     sandbox_mod.SessionSandboxes(settings, client=LocalSandboxClient(tmp_path)))
        await bridge.start("127.0.0.1", port)
        try:
            out = await cm.run_program("print('x' * 5000)", "s")
            assert out["stdout"].startswith("x" * 100) and "clipped" in out["stdout"]
            assert len(out["stdout"]) < 200
        finally:
            await bridge.stop()
            await hub.aclose()

    run(go())
