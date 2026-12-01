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

"""Read-only probe of the Google-managed MCP servers the agent uses.

For each server it prints how many tools it lists, how many publish an
outputSchema and a readOnlyHint, and the result of one read call. The client
negotiates the protocol with each server. It saves each tools/list response as a
JSON fixture, so the stub generator is tested against real schemas.

Auth: an access token from `gcloud auth print-access-token` (default, using the
active gcloud configuration) or Application Default Credentials (--adc). Every
call carries x-goog-user-project.

Usage: python3 tools/mcp_smoke.py --project PROJECT_ID [--out DIR] [--adc] [--server NAME ...]
"""
import argparse
import asyncio
import datetime
import json
import os
import subprocess
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

SERVERS = {
    "gke": "https://container.googleapis.com/mcp/read-only",
    "monitoring": "https://monitoring.googleapis.com/mcp",
    "logging": "https://logging.googleapis.com/mcp",
    "trace": "https://cloudtrace.googleapis.com/mcp",
}
# One cheap read call per server. Arguments are filled from the tool's input schema.
PROBE_TOOL = {
    "gke": "list_clusters",
    "monitoring": "list_metric_descriptors",
    "logging": "list_log_names",
    "trace": "list_traces",
}


def access_token(use_adc):
    if use_adc:
        import google.auth
        import google.auth.transport.requests

        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        creds.refresh(google.auth.transport.requests.Request())
        return creds.token
    out = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def describe(e):
    """One line per underlying error. The SDK wraps failures in ExceptionGroups (task groups)."""
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(describe(sub) for sub in e.exceptions)
    err = getattr(e, "error", None)  # MCPError carries the JSON-RPC error
    if err is not None and hasattr(err, "code"):
        return f"{type(e).__name__}: JSON-RPC {err.code} {getattr(err, 'message', '')}"[:400]
    if type(e).__name__ == "ValidationError" and callable(getattr(e, "errors", None)):
        # pydantic: name each field of the reply that failed validation
        problems = ", ".join(f"{'.'.join(map(str, x['loc']))} {x['type']}" for x in e.errors())
        return f"ValidationError: {getattr(e, 'title', 'reply')} doesn't match the schema: {problems}"[:400]
    return f"{type(e).__name__}: {str(e)[:300]}"


def rfc3339(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def probe_args(tool, project):
    """Fill the probe tool's required arguments from what we know; None if we can't."""
    now = datetime.datetime.now(datetime.timezone.utc)
    known = {
        "parent": f"projects/{project}/locations/-",
        "name": f"projects/{project}",
        "projectId": project,
        "project_id": project,
        "resourceNames": [f"projects/{project}"],
        "startTime": rfc3339(now - datetime.timedelta(hours=1)),
        "endTime": rfc3339(now),
        "pageSize": 5,
    }
    if tool.name == "list_log_names":
        known["parent"] = f"projects/{project}"
    schema = tool.input_schema or {}
    props = schema.get("properties", {})
    args = {}
    for key in schema.get("required", []):
        if key not in known:
            return None, f"no value for required argument {key!r}"
        args[key] = known[key]
    if "pageSize" in props:
        args["pageSize"] = 5
    return args, None


async def probe(name, url, project, token, out_dir):
    headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": project}
    report = {"server": name}
    async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(60.0)) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            tools, cursor = [], None
            while True:
                page = await client.list_tools(cursor=cursor)
                tools += page.tools
                cursor = page.next_cursor
                if not cursor:
                    break
            report["tools"] = len(tools)
            report["output_schema"] = sum(1 for t in tools if t.output_schema)
            report["read_only"] = sum(1 for t in tools if t.annotations and t.annotations.read_only_hint)
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)
                fixture = {
                    "server": name,
                    "url": url,
                    "captured_at": rfc3339(datetime.datetime.now(datetime.timezone.utc)),
                    "tools": [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools],
                }
                with open(os.path.join(out_dir, f"{name}.json"), "w", encoding="utf-8") as f:
                    json.dump(fixture, f, indent=2, sort_keys=True)
                    f.write("\n")
            by_name = {t.name: t for t in tools}
            tool = by_name.get(PROBE_TOOL[name])
            if tool is None:
                report["call"] = f"{PROBE_TOOL[name]} not listed"
                return report
            args, why = probe_args(tool, project)
            if args is None:
                report["call"] = f"{tool.name} skipped: {why}"
                return report
            result = await client.call_tool(tool.name, args)
            size = len(json.dumps(result.structured_content or [c.model_dump(mode="json") for c in result.content]))
            status = "error" if result.is_error else "ok"
            report["call"] = f"{tool.name} {status} ({size} bytes{', structuredContent' if result.structured_content else ''})"
    return report


async def main_async(args):
    token = access_token(args.adc)
    names = args.server or list(SERVERS)
    failures = 0
    for name in names:
        try:
            r = await probe(name, SERVERS[name], args.project, token, args.out)
            print(f"{name:<11} tools {r['tools']:>3}  outputSchema {r['output_schema']:>3}/"
                  f"{r['tools']:<3} readOnlyHint {r['read_only']:>3}/{r['tools']:<3} {r.get('call', '')}")
        except Exception as e:  # report and move on to the next server
            failures += 1
            print(f"{name:<11} FAILED: {describe(e)}")
    if args.out:
        print(f"fixtures: {args.out}")
    return 1 if failures else 0


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", required=True)
    p.add_argument("--out", default="", help="directory for tools/list fixtures (skip saving if empty)")
    p.add_argument("--adc", action="store_true", help="use Application Default Credentials instead of gcloud")
    p.add_argument("--server", action="append", choices=sorted(SERVERS), help="probe only these servers")
    return asyncio.run(main_async(p.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
