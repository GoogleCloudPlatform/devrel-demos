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

"""Sandbox client: one claim per session, stubs written once, runs cleaned up.

The default tests use a fake client. SANDBOX_E2E=1 also runs a program in the
stock python-runtime-sandbox image in Docker, through the real k8s-agent-sandbox
client and a real bridge (it pulls the image; no cluster needed).
"""

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import time
import urllib.request

import pytest
from fakes import LocalSandboxClient
from fakes import ThreadedServer
from fakes import free_port
from fakes import make_fleet_server
from fakes import mcp_app

from sre_agent.codemode import sandbox as sandbox_mod
from sre_agent.codemode import tools as codemode_tools
from sre_agent.codemode.bridge import Bridge
from sre_agent.config import Settings
from sre_agent.servers import McpConnection
from sre_agent.servers import ServerHub
from sre_agent.servers import ServerSpec

RUNTIME_IMAGE = ("registry.k8s.io/agent-sandbox/python-runtime-sandbox:v1.0.7"
                 "@sha256:fc92654c97fe5dff2a7935a845820981026c075d0c1014e5c2c569f5e58204f1")


def run(coro):
    return asyncio.run(coro)


def test_one_claim_per_session_with_labels_and_a_shutdown_time(tmp_path):
    settings = Settings(sandbox_warmpool="code-runner", sandbox_namespace="sandbox", sandbox_claim_ttl_s=1800)
    client = LocalSandboxClient(tmp_path)
    boxes = sandbox_mod.SessionSandboxes(settings, client=client)

    async def go():
        a1 = await boxes.for_session("session-a")
        a2 = await boxes.for_session("session-a")
        b = await boxes.for_session("session-b")
        assert a1 is a2 and a1 is not b and boxes.sessions == 2
        first = client.created[0]
        assert first["warmpool"] == "code-runner" and first["namespace"] == "sandbox"
        assert first["shutdown_after_seconds"] == 1800
        assert first["labels"]["mcp-v2/session"] == sandbox_mod.session_label("session-a")
        assert "session-a" not in json.dumps(client.created)  # the raw session id is not exposed
        await boxes.release("session-a")
        assert client.deleted == [a1.claim_name] and boxes.sessions == 1
        await boxes.close()
        assert client.deleted == [a1.claim_name, b.claim_name]

    run(go())


def test_stub_files_are_written_once_per_version(tmp_path):
    client = LocalSandboxClient(tmp_path)
    boxes = sandbox_mod.SessionSandboxes(Settings(), client=client)

    async def go():
        entry = await boxes.for_session("s")
        files = {"tools/__init__.py": "", "tools/fleet.py": "X = 1\n"}
        assert await sandbox_mod.ensure_files(entry, "v1", files)
        assert not await sandbox_mod.ensure_files(entry, "v1", files)
        assert await sandbox_mod.ensure_files(entry, "v2", files)
        assert entry.sandbox.files.writes.count("tools/fleet.py") == 2

    run(go())


def test_run_command_quotes_the_run_directory():
    cmd = sandbox_mod.run_command("ab12cd", timeout_s=90)
    assert cmd.startswith("cd runs/ab12cd && PYTHONPATH=../.. timeout -s KILL 90 python3 -u main.py;")
    assert cmd.endswith("rm -rf runs/ab12cd; exit $status")
    assert "'runs/a b'" in sandbox_mod.run_command("a b", timeout_s=1)


def test_real_client_is_built_for_the_router():
    settings = Settings(sandbox_router_url="http://sandbox-router-svc.sandbox.svc.cluster.local:8080")
    boxes = sandbox_mod.SessionSandboxes(settings)
    client = boxes._get_client()  # pylint: disable=protected-access
    assert client.connection_config.api_url == settings.sandbox_router_url
    assert client.connection_config.server_port == 8888
    run(client.close())


@pytest.mark.skipif(os.environ.get("SANDBOX_E2E") != "1" or not shutil.which("docker"),
                    reason="opt-in: set SANDBOX_E2E=1 (needs Docker)")
def test_stock_runtime_image_runs_a_program_through_the_bridge(tmp_path):
    from k8s_agent_sandbox.async_sandbox import AsyncSandbox
    from k8s_agent_sandbox.models import SandboxDirectConnectionConfig

    name = f"sre-agent-sandbox-e2e-{secrets.token_hex(4)}"
    # The same settings as k8s/sandbox/template.yaml: non-root, read-only root,
    # a writable /workspace as the base directory, no capabilities.
    subprocess.run(["docker", "run", "-d", "--name", name, "--user", "1000:1000", "--read-only",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "512m",
                    "--tmpfs", "/workspace:uid=1000,gid=1000,mode=0755", "--tmpfs", "/tmp:uid=1000,gid=1000",
                    "-e", "SANDBOX_BASE_DIR=/workspace", "--add-host=host.docker.internal:host-gateway",
                    "-p", "127.0.0.1::8888", RUNTIME_IMAGE], check=True, capture_output=True, timeout=300)
    try:
        port = subprocess.run(["docker", "port", name, "8888/tcp"], check=True, capture_output=True,
                              text=True).stdout.split(":")[-1].strip()
        deadline = time.time() + 60
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.5)

        with ThreadedServer(mcp_app(make_fleet_server())) as fleet:
            async def go():
                bridge_port = free_port()
                settings = Settings(bridge_url=f"http://host.docker.internal:{bridge_port}", run_timeout_s=30)
                spec = ServerSpec("fleet", "fake fleet", fleet.base + "/mcp", ("get_service_health", "get_pod_status"))
                hub = ServerHub(settings, specs=[spec], connections={"fleet": McpConnection("fleet", spec.url)})
                bridge = Bridge(hub.call_read)
                sandbox = AsyncSandbox("local", "local", namespace="sandbox",
                                       connection_config=SandboxDirectConnectionConfig(api_url=f"http://127.0.0.1:{port}"))

                class OneSandbox:
                    async def create_sandbox(self, *a, **kw):
                        return sandbox

                    async def delete_sandbox(self, *a, **kw):
                        pass

                cm = codemode_tools.CodeMode(settings, hub, bridge,
                                             sandbox_mod.SessionSandboxes(settings, client=OneSandbox()))
                await bridge.start("0.0.0.0", bridge_port)
                try:
                    code = ("import json, sys\nfrom tools import fleet\n"
                            "h = fleet.get_service_health(service='gemma-serve')\n"
                            "print(json.dumps({'p95': h['p95_ms'], 'python': sys.version_info[:2]}))\n")
                    out = await cm.run_program(code, "s")
                    assert out["exit_code"] == 0, out
                    data = json.loads(out["stdout"])
                    assert data["p95"] == 9900.0 and data["python"][0] == 3
                    assert out["tool_calls"] == 1
                    # The run's directory, with its token file, is gone after the run.
                    assert await sandbox.files.list("runs") == []
                    assert await sandbox.files.exists("tools/fleet.py")
                finally:
                    await bridge.stop()
                    await hub.aclose()
                    await sandbox.close_connection()

            run(go())
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
