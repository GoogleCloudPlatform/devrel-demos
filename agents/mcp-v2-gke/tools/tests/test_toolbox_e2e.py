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

"""End-to-end check of MCP Toolbox 1.17.0 with the runbook database, in Docker.

Opt-in (it pulls images and starts containers): TOOLBOX_E2E=1 make verify, or
  TOOLBOX_E2E=1 .venv/bin/python -m pytest -q tools/tests/test_toolbox_e2e.py

It starts PostgreSQL 17, creates a login role that stands in for the IAM
database user, loads toolbox/seed.sql twice with psql the way the seed Job does
(non-root, read-only file system), and runs Toolbox with a copy of
toolbox/tools.yaml whose source is a plain "postgres" source. Then the MCP
Python SDK calls Toolbox with protocol 2026-07-28 pinned and in auto mode.
Nothing talks to Google Cloud. The passwords are random and never printed.
"""
import asyncio
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLBOX_IMAGE = "us-central1-docker.pkg.dev/database-toolbox/toolbox/toolbox:1.17.0"
POSTGRES_IMAGE = "postgres:17.12-alpine"
IAM_USER = "toolbox@example-project.iam"
VERSION = "2026-07-28"

pytestmark = pytest.mark.skipif(os.environ.get("TOOLBOX_E2E") != "1" or not shutil.which("docker"),
                                reason="opt-in: set TOOLBOX_E2E=1 (needs Docker)")


def docker(*args, check=True, **kw):
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True, timeout=300, **kw)


def wait_for(fn, what, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return
        time.sleep(1)
    raise AssertionError(f"timed out waiting for {what}")


def psql(net, pg_host, user, password, *args):
    """psql in a throwaway client container, as the seed Job runs it."""
    return docker("run", "--rm", "--network", net, "--user", "65532:65532", "--read-only", "--cap-drop", "ALL",
                  "--security-opt", "no-new-privileges", "-e", f"PGHOST={pg_host}", "-e", "PGDATABASE=runbooks",
                  "-e", f"PGUSER={user}", "-e", "PGPASSWORD", "-e", "PGSSLMODE=disable",
                  "-v", f"{ROOT / 'toolbox' / 'seed.sql'}:/seed/seed.sql:ro", POSTGRES_IMAGE, "psql", *args,
                  check=False, env=dict(os.environ, PGPASSWORD=password))


@pytest.fixture(scope="module")
def toolbox(tmp_path_factory):
    tag = secrets.token_hex(4)
    net, pg, tb = f"tbx-e2e-{tag}", f"tbx-pg-{tag}", f"tbx-tb-{tag}"
    admin_pw, user_pw = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
    try:
        docker("network", "create", net)
        docker("run", "-d", "--name", pg, "--network", net, "--memory", "512m", "-e", "POSTGRES_PASSWORD",
               "-e", "POSTGRES_DB=runbooks", POSTGRES_IMAGE, env=dict(os.environ, POSTGRES_PASSWORD=admin_pw))
        wait_for(lambda: docker("exec", pg, "pg_isready", "-U", "postgres", "-d", "runbooks",
                                check=False).returncode == 0, "postgres")
        r = psql(net, pg, "postgres", admin_pw, "--no-psqlrc", "--set=ON_ERROR_STOP=1", "-c",
                 f"CREATE ROLE \"{IAM_USER}\" LOGIN PASSWORD '{user_pw}'")
        assert r.returncode == 0, r.stderr
        for _ in range(2):  # the seed is safe to run again
            r = psql(net, pg, "postgres", admin_pw, "--no-psqlrc", "--set=ON_ERROR_STOP=1",
                     f"--set=iam_user={IAM_USER}", "--file=/seed/seed.sql")
            assert r.returncode == 0, r.stderr
            assert "INSERT 0 12" in r.stdout and "INSERT 0 30" in r.stdout, r.stdout

        cfg_dir = tmp_path_factory.mktemp("toolbox-config")
        docs = list(yaml.safe_load_all((ROOT / "toolbox" / "tools.yaml").read_text(encoding="utf-8")))
        for i, d in enumerate(docs):
            if d["kind"] == "source":
                docs[i] = {"kind": "source", "name": d["name"], "type": "postgres", "host": pg, "port": "5432",
                           "database": d["database"], "user": IAM_USER, "password": "${DB_PASSWORD}"}
        (cfg_dir / "tools.yaml").write_text(yaml.safe_dump_all(docs, sort_keys=False), encoding="utf-8")
        cfg_dir.chmod(0o755)
        (cfg_dir / "tools.yaml").chmod(0o644)
        docker("run", "-d", "--name", tb, "--network", net, "--memory", "512m", "--read-only",
               "--user", "65532:65532", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "-e", "DB_PASSWORD", "-p", "127.0.0.1::5000", "-v", f"{cfg_dir}:/etc/toolbox:ro", TOOLBOX_IMAGE,
               "--config=/etc/toolbox/tools.yaml", "--address=0.0.0.0", "--port=5000", "--logging-format=JSON",
               "--allowed-hosts=127.0.0.1", "--allowed-origins=http://127.0.0.1", "--disable-reload",
               "--disable-version-check", env=dict(os.environ, DB_PASSWORD=user_pw))
        port = docker("port", tb, "5000/tcp").stdout.split(":")[-1].strip()
        base = f"http://127.0.0.1:{port}"

        def healthy():
            try:
                with urllib.request.urlopen(base + "/healthz", timeout=2) as resp:
                    return resp.status == 200
            except OSError:
                return False

        wait_for(healthy, "toolbox /healthz")
        yield {"base": base, "net": net, "pg": pg, "tb": tb, "user_pw": user_pw}
    finally:
        docker("rm", "-f", tb, pg, check=False)
        docker("network", "rm", net, check=False)


def rows(result):
    return [json.loads(c.text) for c in result.content if getattr(c, "type", "") == "text"]


def test_sdk_pinned_and_auto(toolbox):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async def go():
        for mode in (VERSION, "auto"):
            async with httpx2.AsyncClient(timeout=httpx2.Timeout(30.0)) as http:
                async with Client(streamable_http_client(toolbox["base"] + "/mcp/sre", http_client=http),
                                  mode=mode) as client:
                    assert client.protocol_version == VERSION, mode
                    listed = await client.list_tools()
                    assert listed.ttl_ms == 300000 and listed.cache_scope == "public"
                    assert {t.name for t in listed.tools} == {"search_runbooks", "get_runbook", "recent_incidents"}
                    for t in listed.tools:
                        assert t.annotations.read_only_hint is True, t.name
                    found = await client.call_tool("search_runbooks", {"symptom": "latency"})
                    assert not found.is_error
                    assert rows(found)[0]["id"] == "RB-104", rows(found)
                    one = rows(await client.call_tool("get_runbook", {"id": "RB-104"}))
                    assert len(one) == 1 and "create_change_plan" in one[0]["action"]
                    assert "10 minutes" in one[0]["preconditions"] and "Recreate" in one[0]["preconditions"]
                    inc = rows(await client.call_tool("recent_incidents", {"service": "gemma-serve", "limit": 3}))
                    assert len(inc) == 3 and inc[0]["started_at"] > inc[-1]["started_at"]
                    bad = await client.call_tool("recent_incidents", {"service": "gemma-serve", "limit": 99})
                    assert bad.is_error

    asyncio.run(go())


def test_host_check_spares_healthz(toolbox):
    def status(path, host, method="GET"):
        req = urllib.request.Request(toolbox["base"] + path, method=method, headers={"Host": host},
                                     data=b"{}" if method == "POST" else None)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code

    assert status("/mcp/sre", "10.10.0.2", "POST") == 403  # not the allowed host
    assert status("/healthz", "10.10.0.2") == 200  # health checks skip the host check


def test_the_iam_user_can_only_read(toolbox):
    r = psql(toolbox["net"], toolbox["pg"], IAM_USER, toolbox["user_pw"], "--no-psqlrc", "-c",
             "SELECT count(*) FROM runbooks")
    assert r.returncode == 0 and "12" in r.stdout, r.stderr
    for stmt in ("INSERT INTO runbooks VALUES ('x','x','x','x','x','x')", "DELETE FROM incidents",
                 "CREATE TABLE t (i int)"):
        r = psql(toolbox["net"], toolbox["pg"], IAM_USER, toolbox["user_pw"], "--no-psqlrc", "-c", stmt)
        assert r.returncode != 0 and "permission denied" in r.stderr, (stmt, r.stderr)
