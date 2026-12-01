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

"""Tests for bench/stateless/toolbox_requests.py.

The log lines follow the request log MCP Toolbox 1.17.0 writes with
--logging-format JSON (one line per request, as seen in a local container).
"""
import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "stateless" / "toolbox_requests.py"
sys.path.insert(0, str(SCRIPT.parent))

import toolbox_requests as tr  # noqa: E402

DELETED_AT = "2026-11-18T03:01:00.250000000Z"


def log_line(ts, method="POST", path="/mcp/sre", status=200):
    return json.dumps({
        "timestamp": ts, "severity": "INFO",
        "message": f"{method} {path} => HTTP {status} (1.2ms)",
        "requestPath": path, "host": "10.10.0.2", "scheme": "http",
        "httpRequest": {"requestUrl": f"http://10.10.0.2{path}", "requestMethod": method,
                        "remoteIp": "10.10.16.5:41234", "protocol": "HTTP/1.1", "status": status},
    })


def summary(**over):
    s = {"test": "s1b", "pass": True, "protocol": "2026-07-28", "pods_before": ["toolbox-a", "toolbox-b"],
         "deleted_pod": "toolbox-a", "deleted_at": DELETED_AT, "replacement": "toolbox-c"}
    s.update(over)
    return s


def test_counts_split_at_the_deletion_and_skip_health_checks():
    lines = [
        log_line("2026-11-18T03:00:10.1Z"),
        log_line("2026-11-18T03:00:12.123456789Z", method="GET", path="/healthz"),
        log_line("2026-11-18T03:00:59.999999999Z", status=503),
        log_line("2026-11-18T03:01:00.250000001Z"),
        log_line("2026-11-18T03:01:30Z", path="/mcp"),
        "Starting MCP Toolbox for Databases (not JSON)",
        json.dumps({"timestamp": "2026-11-18T03:01:40Z", "message": "POST /mcp/sre/ => HTTP 200 (2ms)"}),
    ]
    before, after, not_ok = tr.count(lines, "/mcp/sre", tr.parse_time(DELETED_AT))
    assert (before, after, not_ok) == (2, 2, 1)


def test_evaluate_passes_when_both_pods_served_before_and_the_new_pod_after():
    per_pod = {"toolbox-a": (30, 2), "toolbox-b": (31, 40), "toolbox-c": (0, 25)}
    per_pod = {k: (v[0], v[1], 0) for k, v in per_pod.items()}
    verdict = tr.evaluate(summary(), per_pod)
    assert verdict["pass"], verdict


def test_evaluate_fails_on_an_idle_pod_or_a_silent_replacement():
    v = tr.evaluate(summary(), {"toolbox-a": (0, 0, 0), "toolbox-b": (60, 60, 0), "toolbox-c": (0, 10, 0)})
    assert not v["pass"] and "toolbox-a served no calls" in v["failure"]
    v = tr.evaluate(summary(), {"toolbox-a": (30, 0, 0), "toolbox-b": (30, 60, 0), "toolbox-c": (0, 0, 0)})
    assert not v["pass"] and "replacement toolbox-c served no calls" in v["failure"]
    v = tr.evaluate(summary(replacement=""), {"toolbox-a": (30, 0, 0), "toolbox-b": (30, 60, 0)})
    assert not v["pass"] and "no replacement" in v["failure"]
    assert not tr.evaluate(None, {})["pass"]


def test_cli(tmp_path):
    out = tmp_path / "s1b.jsonl"
    out.write_text("\n".join([
        json.dumps({"test": "s1b", "step": "pods before", "pods": ["toolbox-a", "toolbox-b"]}),
        json.dumps({"test": "s1b", "call": 1, "ok": True}),
        json.dumps(summary()),
    ]) + "\n")
    logs = tmp_path / "pods"
    logs.mkdir()
    (logs / "toolbox-a.log").write_text(log_line("2026-11-18T03:00:30Z") + "\n")
    (logs / "toolbox-b.log").write_text(log_line("2026-11-18T03:00:31Z") + "\n" + log_line("2026-11-18T03:01:31Z") + "\n")
    (logs / "toolbox-c.log").write_text(log_line("2026-11-18T03:01:45Z") + "\n")
    r = subprocess.run([sys.executable, str(SCRIPT), "--summary", str(out), *sorted(map(str, logs.iterdir()))],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = [json.loads(line) for line in r.stdout.splitlines()]
    assert rows[0] == {"pod": "toolbox-a", "role": "deleted", "before_deletion": 1, "after_deletion": 0, "not_http_200": 0}
    assert rows[2]["role"] == "replacement" and rows[2]["after_deletion"] == 1
    assert rows[-1]["check"] == "s1b-requests" and rows[-1]["pass"] is True
    (logs / "toolbox-c.log").write_text("")
    r = subprocess.run([sys.executable, str(SCRIPT), "--summary", str(out), *sorted(map(str, logs.iterdir()))],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 1 and json.loads(r.stdout.splitlines()[-1])["pass"] is False
