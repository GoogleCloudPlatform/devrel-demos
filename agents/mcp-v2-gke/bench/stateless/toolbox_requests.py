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

"""Count the MCP requests each Toolbox pod served during proof S1b.

MCP Toolbox logs one JSON line per HTTP request (with --logging-format JSON),
for example:

  {"timestamp":"...Z","message":"POST /mcp/sre => HTTP 200 (1.2ms)",
   "requestPath":"/mcp/sre","httpRequest":{"requestMethod":"POST","status":200,...}}

S1b's summary line (the last line of the Job's output) says which pod was
deleted and when. This script counts each pod's POST requests on the MCP path
before and after that moment, and checks that every pod that was there at the
start served calls before the deletion and that the replacement pod served
calls after it. Health checks (GET /healthz) don't count.

Usage: python3 bench/stateless/toolbox_requests.py --summary S1B.jsonl
         [--path /mcp/sre] POD.log ...   (each log file is named after its pod)
Prints one JSON line per pod and a verdict line; exits 1 when the check fails.
"""
import argparse
import datetime
import json
import os
import re
import sys

MESSAGE = re.compile(r"^(?P<method>[A-Z]+) (?P<path>\S+) => HTTP (?P<status>\d+)")


def parse_time(value):
    """An RFC 3339 timestamp as an aware datetime (nanoseconds are cut to microseconds)."""
    if not value:
        return None
    m = re.match(r"^(.*?T\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$", value.strip())
    if not m:
        return None
    frac = (m.group(2) or "")[:7]
    zone = "+00:00" if m.group(3) == "Z" else m.group(3)
    return datetime.datetime.fromisoformat(m.group(1) + frac + zone)


def request(line, path):
    """(time, status) if the log line is a POST on path, else None."""
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    if not isinstance(entry, dict):
        return None
    http = entry.get("httpRequest") or {}
    method, req_path, status = http.get("requestMethod"), entry.get("requestPath"), http.get("status")
    if method is None or req_path is None:
        m = MESSAGE.match(str(entry.get("message", "")))
        if not m:
            return None
        method, req_path, status = m.group("method"), m.group("path"), int(m.group("status"))
    if method != "POST" or req_path.rstrip("/") != path.rstrip("/"):
        return None
    return parse_time(entry.get("timestamp")), status


def count(lines, path, deleted_at):
    """Requests on path before and after deleted_at, and how many were not HTTP 200."""
    before = after = not_ok = 0
    for line in lines:
        r = request(line, path)
        if r is None:
            continue
        when, status = r
        if status != 200:
            not_ok += 1
        if deleted_at is not None and when is not None and when >= deleted_at:
            after += 1
        else:
            before += 1
    return before, after, not_ok


def load_summary(path):
    """The S1b summary: the last JSON line with test s1b and a pass field."""
    summary = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("test") == "s1b" and "pass" in entry:
                summary = entry
    return summary


def evaluate(summary, per_pod):
    """The verdict for per_pod, a dict of pod name to (before, after, not_ok)."""
    problems = []
    if summary is None:
        return {"check": "s1b-requests", "pass": False, "failure": "the S1b output has no summary line"}
    deleted, replacement = summary.get("deleted_pod"), summary.get("replacement")
    if not deleted or not summary.get("deleted_at"):
        problems.append("S1b deleted no pod")
    for pod in summary.get("pods_before") or []:
        if pod not in per_pod:
            problems.append(f"no log for {pod}")
        elif per_pod[pod][0] == 0:
            problems.append(f"{pod} served no calls before the deletion")
    if not replacement:
        problems.append("S1b saw no replacement pod")
    elif replacement not in per_pod:
        problems.append(f"no log for the replacement {replacement}")
    elif per_pod[replacement][1] == 0:
        problems.append(f"the replacement {replacement} served no calls after the deletion")
    verdict = {"check": "s1b-requests", "pass": not problems, "deleted_pod": deleted,
               "deleted_at": summary.get("deleted_at"), "replacement": replacement}
    if problems:
        verdict["failure"] = "; ".join(problems)
    return verdict


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--summary", required=True, help="the S1b Job output (JSON lines)")
    ap.add_argument("--path", default="/mcp/sre", help="the MCP path as Toolbox sees it")
    ap.add_argument("logs", nargs="*", help="one log file per pod, named POD.log")
    args = ap.parse_args(argv[1:])

    summary = load_summary(args.summary)
    deleted_at = parse_time(summary.get("deleted_at")) if summary else None
    per_pod = {}
    for log_path in args.logs:
        pod = os.path.basename(log_path)
        pod = pod[:-4] if pod.endswith(".log") else pod
        with open(log_path, encoding="utf-8", errors="replace") as f:
            per_pod[pod] = count(f, args.path, deleted_at)
    roles = {}
    if summary:
        for pod in summary.get("pods_before") or []:
            roles[pod] = "kept"
        if summary.get("deleted_pod"):
            roles[summary["deleted_pod"]] = "deleted"
        if summary.get("replacement"):
            roles[summary["replacement"]] = "replacement"
    for pod in sorted(per_pod):
        before, after, not_ok = per_pod[pod]
        print(json.dumps({"pod": pod, "role": roles.get(pod, "other"), "before_deletion": before,
                          "after_deletion": after, "not_http_200": not_ok}))
    verdict = evaluate(summary, per_pod)
    print(json.dumps(verdict))
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
