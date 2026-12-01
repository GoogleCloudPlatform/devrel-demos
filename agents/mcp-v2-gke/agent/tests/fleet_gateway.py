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

"""fleet-ops built with its test-only fake backend, behind a local stand-in for
the Gateway: a read backend, a write backend, and a proxy that routes on the
Mcp-Name header the way the HTTPRoute does. Skipped when Go is missing."""

import contextlib
import os
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request

import httpx2
import pytest
from conftest import AGENT_DIR
from fakes import ThreadedServer
from fakes import free_port
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

FLEET_DIR = AGENT_DIR.parent / "fleet"
TOKEN = "local-test-token"  # the fake backend's static token
WRITE_TOOLS = {"create_change_plan", "apply_change_plan"}


def _wait_healthy(base, proc, log):
    deadline = time.time() + 30
    while True:
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=2) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError):
            pass
        if proc.poll() is not None or time.time() > deadline:
            raise RuntimeError("fleet-ops did not start:\n" + log.read_text())
        time.sleep(0.2)


@contextlib.contextmanager
def fleet_ops(binary, tmp, mode, pod):
    port = free_port()
    log = tmp / f"{pod}.log"
    args = [binary, f"--mode={mode}", f"--addr=127.0.0.1:{port}", "--fake-backend"]
    if mode == "write":
        key = tmp / "hmac-key"
        if not key.exists():
            key.write_text(secrets.token_urlsafe(32))
            key.chmod(0o600)
        args.append(f"--hmac-key-file={key}")
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["POD_NAME"] = pod
    with open(log, "w", encoding="utf-8") as out:
        proc = subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, env=env)
        base = f"http://127.0.0.1:{port}"
        try:
            _wait_healthy(base, proc, log)
            yield base
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def gateway_app(read_base, write_base, seen):
    """Routes like the HTTPRoute: the two write tools by Mcp-Name, everything else to the read backend."""
    client = httpx2.AsyncClient(timeout=30)

    async def proxy(request: Request) -> Response:
        name = request.headers.get("mcp-name", "")
        backend = write_base if name in WRITE_TOOLS else read_base
        seen.append((request.headers.get("mcp-method", ""), name, "write" if backend == write_base else "read"))
        headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")}
        upstream = await client.request(request.method, backend + "/mcp", headers=headers,
                                        content=await request.body())
        out_headers = {k: v for k, v in upstream.headers.items()
                       if k.lower() not in ("content-length", "transfer-encoding", "content-encoding")}
        return Response(upstream.content, status_code=upstream.status_code, headers=out_headers)

    return Starlette(routes=[Route("/mcp", proxy, methods=["GET", "POST", "DELETE"])])


def build_fleet_ops(tmp):
    """Builds fleet-ops with its fake backend into tmp and returns the binary's path; skips without Go."""
    go = shutil.which("go")
    if not go:
        pytest.skip("go not found")
    binary = str(tmp / "fleet-ops")
    subprocess.run([go, "build", "-tags", "fakebackend", "-o", binary, "./cmd/fleet-ops"], cwd=FLEET_DIR, check=True)
    return binary


@contextlib.contextmanager
def running_gateway(binary, tmp):
    """A fresh read backend, write backend and Gateway stand-in (so a fresh fake fleet)."""
    token_file = tmp / "token"
    token_file.write_text(TOKEN + "\n")
    seen = []
    with fleet_ops(binary, tmp, "read", "fleet-ops-read-local") as read_base, \
            fleet_ops(binary, tmp, "write", "fleet-ops-write-local") as write_base, \
            ThreadedServer(gateway_app(read_base, write_base, seen)) as gw:
        yield {"url": gw.base + "/mcp", "token_file": str(token_file), "seen": seen, "write_base": write_base}


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fleet-ops")
    with running_gateway(build_fleet_ops(tmp), tmp) as gw:
        yield gw
