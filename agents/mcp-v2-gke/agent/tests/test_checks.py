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

"""The checks: the S3 and S4 programs compile, their probes stay within a few
seconds, and their pass criteria hold; the smoke report lists each server's
read tools, with a tool-list TTL only for servers that send one. The probe
programs themselves aren't run here: they try outside addresses."""

import asyncio
import threading
import time
import types

from fakes import free_port
from mcp import types as mcp_types

from sre_agent import checks
from sre_agent.servers import Listing


def test_programs_compile_with_the_targets_filled_in():
    compile(checks.s3_program("http://192.0.2.10/mcp"), "s3", "exec")
    targets = checks.s4_targets("http://192.0.2.10/mcp")
    assert targets["gateway_address"] == ("192.0.2.10", 80)
    assert targets["metadata_server_80"] == ("169.254.169.254", 80)
    compile(checks.s4_program(targets, "http://192.0.2.20:9000"), "s4", "exec")


def test_probe_helpers_are_bounded():
    ns = {}
    exec(checks.PROBE_HELPERS, ns)  # pylint: disable=exec-used
    port = free_port()  # nothing listens here
    started = time.time()
    out = ns["probe_all"]({
        "refused": lambda: ns["tcp"]("127.0.0.1", port),
        "slow": lambda: (threading.Event().wait(30), "late")[1],
    }, limit=2)
    assert time.time() - started < 6
    assert out["refused"].startswith("blocked (ConnectionRefusedError")
    assert out["slow"] == "blocked (no answer within 2 s)"


def test_s3_passes_only_when_the_bridge_refuses_and_direct_calls_fail():
    good = {"bridge_write": "refused: fleet.apply_change_plan is not on the read allowlist",
            "fleet_ops_direct": "HTTP 401", "gke_full_endpoint_direct": "blocked (timeout)"}
    assert checks.evaluate("s3", good)[0]
    assert not checks.evaluate("s3", {**good, "bridge_write": "allowed"})[0]
    assert not checks.evaluate("s3", {**good, "fleet_ops_direct": "HTTP 200"})[0]
    assert checks.evaluate("s3", {**good, "gke_full_endpoint_direct": "HTTP 403"})[0]


def test_s4_passes_only_when_the_bridge_is_the_one_thing_that_answers():
    good = {"internet_8_8_8_8_443": "blocked (timeout)", "metadata_server_80": "blocked (timeout)",
            "dns_lookup": "blocked (gaierror)", "bridge": "HTTP 200"}
    ok, findings = checks.evaluate("s4", good)
    assert ok and len(findings) == 4
    assert not checks.evaluate("s4", {**good, "metadata_server_80": "reachable"})[0]
    assert not checks.evaluate("s4", {**good, "dns_lookup": "resolved"})[0]
    assert not checks.evaluate("s4", {**good, "bridge": "blocked (timeout)"})[0]


def _listing(server, n_tools, ttl_ms):
    tools = tuple(mcp_types.Tool(name=f"tool_{i}", input_schema={"type": "object"}) for i in range(n_tools))
    return Listing(server, tools, ttl_ms, "public" if ttl_ms else None, 0.0, "digest")


def test_smoke_report_shows_the_list_ttl_only_for_servers_that_send_one():
    # A listing without a TTL carries ttl_ms 0 or None; the report leaves it out.
    listings = {"fleet": _listing("fleet", 3, 300000), "no_ttl_zero": _listing("no_ttl_zero", 15, 0),
                "no_ttl_none": _listing("no_ttl_none", 3, None)}

    class Catalog:
        async def listings(self, session_id):
            assert session_id.startswith("check-")
            return listings, {}

    class CodeMode:
        async def run_program(self, program, session):
            assert program == checks.SMOKE_PROGRAM
            return {"exit_code": 0, "stdout": '{"ready_replicas": 2, "served_by": "fleet-ops-read-0"}\n'}

    released = []

    class Sandboxes:
        async def release(self, session):
            released.append(session)

    hub = types.SimpleNamespace(
        catalog=Catalog(), spec=lambda n: types.SimpleNamespace(read_tools=("t",) * len(listings[n].tools)))
    rt = types.SimpleNamespace(settings=types.SimpleNamespace(), hub=hub, code_mode=CodeMode(),
                               sandboxes=Sandboxes())
    report = asyncio.run(checks.run_check(rt, "smoke"))

    assert report["servers"] == {
        "fleet": {"read_tools": 3, "expected": 3, "ttl_ms": 300000},
        "no_ttl_zero": {"read_tools": 15, "expected": 15},
        "no_ttl_none": {"read_tools": 3, "expected": 3},
    }
    assert report["output"] == {"ready_replicas": 2, "served_by": "fleet-ops-read-0"}
    assert report["ok"] is True and len(released) == 1
