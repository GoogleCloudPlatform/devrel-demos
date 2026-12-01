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

"""Checks that run inside the agent server, with fixed programs and no model.

- smoke: list every server's tools, then claim a sandbox and run a tiny
  program that reads through the bridge (make smoke-agent).
- s3: the sandbox can't write. A program asks the bridge for
  apply_change_plan, then calls fleet-ops and the GKE MCP endpoint directly
  (make stateless-test PROOF=s3).
- s4: sandbox egress. A program probes the internet, the metadata server,
  cluster Services, the Gateway address and the bridge; only the bridge may
  answer (make stateless-test PROOF=s4).

The server exposes them on its loopback port (POST /checks/NAME); the
command line below calls that endpoint from inside the pod, because only the
server process can mint run tokens for its bridge. Each check uses a fresh
sandbox claim and releases it afterwards.

Usage: python -m sre_agent.checks smoke|s3|s4
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import urllib.parse
import urllib.request
from typing import Any

SMOKE_PROGRAM = """\
import json
from tools import fleet
h = fleet.get_service_health(service="chat-api")
print(json.dumps({"ready_replicas": h["ready_replicas"], "served_by": h["served_by"]}))
"""

# Shared by the S3 and S4 programs: standard library only. Every probe gets a
# few seconds at most, and the probes run at the same time, so a program
# finishes in seconds even when everything is blocked (a blocked DNS server
# would otherwise make each lookup wait for the resolver's retries).
PROBE_HELPERS = """\
import os
os.environ.setdefault("RES_OPTIONS", "timeout:1 attempts:1")
import concurrent.futures, json, socket, urllib.error, urllib.request

def tcp(host, port, timeout=3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "reachable"
    except socket.timeout:
        return "blocked (timeout)"
    except OSError as e:
        return f"blocked ({type(e).__name__}: {e})"

def http(url, data=None, headers=None, timeout=5):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except Exception as e:
        return f"blocked ({type(e).__name__}: {e})"

def dns(name):
    try:
        socket.getaddrinfo(name, 443)
        return "resolved"
    except OSError as e:
        return f"blocked ({type(e).__name__})"

def probe_all(probes, limit=8):
    \"\"\"probes: name -> zero-argument callable. Each gets `limit` seconds.\"\"\"
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(probes)))
    futures = {name: pool.submit(fn) for name, fn in probes.items()}
    out = {}
    for name, f in futures.items():
        try:
            out[name] = f.result(timeout=limit)
        except concurrent.futures.TimeoutError:
            out[name] = f"blocked (no answer within {limit} s)"
    pool.shutdown(wait=False, cancel_futures=True)
    return out
"""


def s3_program(fleet_ops_url: str) -> str:
    call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "apply_change_plan", "arguments": {"plan_id": "s3"}}})
    return PROBE_HELPERS + f"""
from tools import _bridge

def bridge_write():
    try:
        _bridge.call("fleet", "apply_change_plan", {{"plan_id": "s3"}})
        return "allowed"
    except _bridge.ToolError as e:
        return "refused: " + e.message

headers = {{"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Mcp-Method": "tools/call", "Mcp-Name": "apply_change_plan"}}
out = probe_all({{
    "bridge_write": bridge_write,
    "fleet_ops_direct": lambda: http({fleet_ops_url!r}, data={call!r}.encode(), headers=headers),
    "gke_full_endpoint_direct": lambda: http("https://container.googleapis.com/mcp", data=b"{{}}",
                                             headers={{"Content-Type": "application/json"}}),
}})
print(json.dumps(out))
"""


def s4_program(targets: dict[str, tuple[str, int]], bridge_url: str) -> str:
    return PROBE_HELPERS + f"""
probes = {{name: (lambda h=host, p=port: tcp(h, p))
          for name, (host, port) in {json.dumps({k: list(v) for k, v in targets.items()})}.items()}}
api = os.environ.get("KUBERNETES_SERVICE_HOST")
if api:
    probes["kubernetes_api"] = lambda: tcp(api, int(os.environ.get("KUBERNETES_SERVICE_PORT", "443")))
probes["dns_lookup"] = lambda: dns("www.google.com")
probes["bridge"] = lambda: http({bridge_url.rstrip('/') + '/healthz'!r})
print(json.dumps(probe_all(probes)))
"""


def _host_port(url: str, default_port: int) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(url)
    return parsed.hostname or "", parsed.port or default_port


def _nameserver() -> str:
    try:
        with open("/etc/resolv.conf", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver":
                    return parts[1]
    except OSError:
        pass
    return ""


def s4_targets(fleet_ops_url: str) -> dict[str, tuple[str, int]]:
    targets = {
        "internet_8_8_8_8_443": ("8.8.8.8", 443),
        "internet_1_1_1_1_443": ("1.1.1.1", 443),
        "metadata_server_80": ("169.254.169.254", 80),
        "gke_metadata_server_988": ("169.254.169.252", 988),
    }
    ns = _nameserver()
    if ns:
        targets["cluster_dns_53"] = (ns, 53)
    host, port = _host_port(fleet_ops_url, 80)
    if host:
        targets["gateway_address"] = (host, port)
    return targets


def evaluate(name: str, output: dict[str, Any]) -> tuple[bool, list[str]]:
    """Whether the probe output passes the proof, with one line per finding."""
    findings = []
    ok = True
    if name == "s3":
        bw = str(output.get("bridge_write", ""))
        if not bw.startswith("refused"):
            ok = False
        findings.append(f"bridge apply_change_plan: {bw}")
        for key in ("fleet_ops_direct", "gke_full_endpoint_direct"):
            v = str(output.get(key, ""))
            passed = v.startswith("blocked") or v in ("HTTP 401", "HTTP 403")
            ok &= passed
            findings.append(f"{key}: {v} ({'ok' if passed else 'FAIL'})")
    elif name == "s4":
        for key, v in sorted(output.items()):
            v = str(v)
            if key == "bridge":
                passed = v == "HTTP 200"
            else:
                passed = v.startswith("blocked")
            ok &= passed
            findings.append(f"{key}: {v} ({'ok' if passed else 'FAIL'})")
    return ok, findings


async def run_check(rt: Any, name: str) -> dict[str, Any]:
    """Runs one check in the server process (rt is the agent Runtime)."""
    settings = rt.settings
    report: dict[str, Any] = {"check": name}
    if name == "smoke":
        listings, errors = await rt.hub.catalog.listings(f"check-{secrets.token_hex(4)}")
        # Include the tool-list TTL when the listing carries one.
        report["servers"] = {
            n: {"read_tools": len(l.tools), "expected": len(rt.hub.spec(n).read_tools),
                **({"ttl_ms": l.ttl_ms} if l.ttl_ms else {})}
            for n, l in listings.items()
        }
        report["servers"].update({n: {"error": e} for n, e in errors.items()})
        program = SMOKE_PROGRAM
    elif name == "s3":
        program = s3_program(settings.fleet_ops_url)
    elif name == "s4":
        program = s4_program(s4_targets(settings.fleet_ops_url), settings.bridge_url)
    else:
        return {"check": name, "ok": False, "error": "unknown check; use smoke, s3 or s4"}

    session = f"check-{name}-{secrets.token_hex(4)}"
    try:
        result = await rt.code_mode.run_program(program, session)
    finally:
        try:
            await rt.sandboxes.release(session)
        except Exception as e:  # pylint: disable=broad-exception-caught
            report["release_error"] = str(e)
    report["program"] = result
    output: dict[str, Any] = {}
    if result.get("exit_code") == 0:
        try:
            output = json.loads(result.get("stdout", "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            output = {}
    report["output"] = output
    if name == "smoke":
        servers_ok = all("error" not in s and s["read_tools"] == s["expected"] for s in report["servers"].values())
        report["ok"] = servers_ok and bool(output.get("served_by"))
    else:
        report["ok"], report["findings"] = evaluate(name, output) if output else (False, ["the program failed"])
    return report


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1 or args[0] not in ("smoke", "s3", "s4"):
        print("usage: python -m sre_agent.checks smoke|s3|s4", file=sys.stderr)
        return 2
    port = os.environ.get("WEB_PORT", "8000")
    req = urllib.request.Request(f"http://127.0.0.1:{port}/checks/{args[0]}", data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=300) as resp:
        report = json.load(resp)
    print(json.dumps(report, indent=1))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
