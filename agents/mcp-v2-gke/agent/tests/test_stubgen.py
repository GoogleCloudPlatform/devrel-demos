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

"""Stub generator: golden files from the captured tools/list results, and the
generated modules import and type-check.

Set UPDATE_GOLDEN=1 to rewrite tests/golden after an intended change.
"""

import importlib
import inspect
import os
import shutil
import subprocess
import sys
import typing

import pytest
from conftest import TESTS_DIR
from conftest import load_tools

from sre_agent import servers
from sre_agent.codemode import stubgen
from sre_agent.codemode import tools as codemode_tools

GOLDEN = TESTS_DIR / "golden"
SERVERS = {
    # server: (title, rows, read tools)
    "fleet": ("fleet-ops", False, servers.FLEET_READ_TOOLS),
    "gke": ("GKE", False, servers.GKE_READ_TOOLS),
    "monitoring": ("Cloud Monitoring", False, servers.MONITORING_READ_TOOLS),
    "logging": ("Cloud Logging", False, servers.LOGGING_READ_TOOLS),
    "trace": ("Cloud Trace", False, servers.TRACE_READ_TOOLS),
    "toolbox": ("MCP Toolbox", True, servers.TOOLBOX_READ_TOOLS),
}


def listings():
    out = {}
    for server, (title, rows, read) in SERVERS.items():
        tools = [t for t in load_tools(server) if t["name"] in read]
        assert {t["name"] for t in tools} == set(read), server
        out[server] = (title, rows, tools)
    return out


@pytest.fixture(scope="module")
def bundle():
    return stubgen.build_bundle(listings(), "test")


@pytest.mark.parametrize("server", list(SERVERS))
def test_golden(bundle, server):
    source = bundle.modules[server].module_source()
    path = GOLDEN / f"{server}.py.golden"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(source, encoding="utf-8")
    assert path.exists(), f"missing {path.name}; run with UPDATE_GOLDEN=1"
    assert source == path.read_text(encoding="utf-8"), f"{server} stubs changed; run with UPDATE_GOLDEN=1 if intended"


@pytest.fixture(scope="module")
def package(bundle, tmp_path_factory):
    root = tmp_path_factory.mktemp("stubs")
    for rel, content in bundle.files(codemode_tools.RUNTIME_SOURCE).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    sys.path.insert(0, str(root))
    for name in [m for m in sys.modules if m == "tools" or m.startswith("tools.")]:
        del sys.modules[name]
    try:
        yield root
    finally:
        sys.path.remove(str(root))
        for name in [m for m in sys.modules if m == "tools" or m.startswith("tools.")]:
            del sys.modules[name]


def test_modules_import_and_their_annotations_resolve(bundle, package):
    for server, (_, rows, read) in SERVERS.items():
        mod = importlib.import_module(f"tools.{server}")
        assert sorted(mod.__all__) == sorted(read)
        for name in read:
            fn = getattr(mod, name)
            hints = typing.get_type_hints(fn)
            params = inspect.signature(fn).parameters
            assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in params.values()), name
            schema = next(t for t in load_tools(server) if t["name"] == name)["inputSchema"]
            props = schema.get("properties", {})
            assert {stubgen.py_name(p) for p in props} == set(params), name
            for required in schema.get("required", []):
                assert params[stubgen.py_name(required)].default is inspect.Parameter.empty
            if rows:
                assert hints["return"] == list[dict[str, typing.Any]]
        for cls in bundle.modules[server].classes:
            typing.get_type_hints(getattr(mod, cls))  # every forward reference resolves


def test_typed_shapes_follow_the_schemas(bundle, package):
    fleet = importlib.import_module("tools.fleet")
    health = typing.get_type_hints(fleet.get_service_health)
    assert typing.get_args(health["service"]) == ("chat-api", "gemma-serve", "loadgen")
    result = health["return"]
    fields = typing.get_type_hints(result)
    assert typing.get_args(fields["p95_ms"]) == (float, type(None))  # the server says it can be null
    assert "slo" in fields
    gke = importlib.import_module("tools.gke")
    pool = typing.get_type_hints(gke.get_node_pool)["return"]
    assert typing.get_type_hints(pool)["nodePool"] is typing.Any  # decoded from JSON by the bridge
    assert "Status" in bundle.modules["gke"].classes  # a shared $defs class


def test_stub_for_one_tool_carries_its_classes(bundle):
    text = bundle.modules["fleet"].stub_for("get_pod_status")
    assert "def get_pod_status(*, service:" in text
    assert "class GetPodStatusResult" in text and "class GetPodStatusPod(" in text
    assert "get_service_health" not in text
    assert bundle.find("fleet.get_pod_status") is not None and bundle.find("get_runbook") is not None
    assert bundle.find("fleet.nope") is None


def test_index_has_one_line_per_read_tool(bundle):
    index = bundle.index()
    assert len(index) == sum(len(r) for _, _, r in SERVERS.values())
    assert "fleet.get_service_health(service, window_minutes?): " in "\n".join(index)
    assert all(len(line) < 260 for line in index)


GOOD_PROGRAM = '''
from tools import fleet, gke, monitoring, toolbox, parallel, ToolError

health = fleet.get_service_health(service="gemma-serve", window_minutes=10)
p95: float = health["p95_ms"] or 0.0
rows = toolbox.search_runbooks(symptom="latency")
first: str = rows[0]["id"]
pool = gke.get_node_pool(name="projects/p/locations/l/clusters/c/nodePools/l4")
both = parallel(lambda: fleet.get_service_health(service="chat-api"),
                lambda: fleet.get_pod_status(service="chat-api"))
prom = monitoring.query_range(name="projects/p", query="up")
try:
    fleet.list_rollouts(service="gemma-serve", limit=2)
except ToolError as e:
    print(e.server, e.tool, e.message)
print(p95, first, pool.get("nodePool"), len(both), prom.get("status"))
'''

BAD_PROGRAM = '''
from tools import fleet
fleet.get_service_health(service="no-such-service")
fleet.get_service_health("gemma-serve")
'''


@pytest.mark.skipif(shutil.which("mypy") is None and importlib.util.find_spec("mypy") is None,
                    reason="mypy not installed")
def test_generated_modules_type_check(package, tmp_path):
    (package / "good.py").write_text(GOOD_PROGRAM, encoding="utf-8")
    (package / "bad.py").write_text(BAD_PROGRAM, encoding="utf-8")
    cmd = [sys.executable, "-m", "mypy", "--cache-dir", str(tmp_path / "cache"), "--no-error-summary",
           "--strict-optional", "--disable-error-code=import-untyped"]
    good = subprocess.run(cmd + ["tools", "good.py"], cwd=package, capture_output=True, text=True, timeout=300)
    assert good.returncode == 0, good.stdout + good.stderr
    bad = subprocess.run(cmd + ["bad.py"], cwd=package, capture_output=True, text=True, timeout=300)
    assert bad.returncode != 0
    assert "no-such-service" in bad.stdout and "Too many positional arguments" in bad.stdout, bad.stdout
