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

"""Read-only fleet health from Managed Service for Prometheus.

Runs a fixed set of PromQL queries (vLLM latency and queue, load generator
traffic, chat-api cache and memory, container restarts) through the Cloud
Monitoring PromQL API and prints the current values. Use it to see a baseline
and to check that a fault state shows its symptom.

Auth: an access token from `gcloud auth print-access-token` (the active gcloud
configuration). Standard library only.

Usage: python3 tools/fleet_health.py --project PROJECT_ID [--window 5m] [--query PROMQL ...]
"""
import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

QUERIES = [
    ("vLLM p50 latency (s)", "histogram_quantile(0.50, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket[{w}])))"),
    ("vLLM p95 latency (s)", "histogram_quantile(0.95, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket[{w}])))"),
    ("vLLM requests running", "sum(vllm:num_requests_running)"),
    ("vLLM requests waiting", "sum(vllm:num_requests_waiting)"),
    ("vLLM KV cache usage (0-1)", "max(vllm:kv_cache_usage_perc)"),
    ("loadgen requests/s by code", "sum by (code)(rate(loadgen_requests_total[{w}]))"),
    ("loadgen p95 latency (s)", "histogram_quantile(0.95, sum by (le)(rate(loadgen_request_seconds_bucket[{w}])))"),
    ("chat-api cache items", "sum(chat_cache_items)"),
    ("resident memory in apps (MiB)", 'max by (pod)(process_resident_memory_bytes{{namespace="apps"}}) / 1048576'),
    ("container restarts in the last hour",
     'sum by (namespace_name, pod_name)(increase(kubernetes_io:container_restart_count'
     '{{monitored_resource="k8s_container", namespace_name=~"apps|inference"}}[1h])) > 0'),
]


def token():
    out = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def query(project, tok, promql):
    url = (f"https://monitoring.googleapis.com/v1/projects/{project}/location/global/prometheus/api/v1/query?"
           + urllib.parse.urlencode({"query": promql}))
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "x-goog-user-project": project})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}"
    if body.get("status") != "success":
        return None, str(body)[:200]
    return body["data"].get("result", []), None


def show(label, result):
    if not result:
        print(f"  {label:<38} (no data)")
        return
    for series in result:
        metric = {k: v for k, v in series.get("metric", {}).items() if k != "__name__"}
        value = series.get("value", [None, "nan"])[1]
        try:
            text = f"{float(value):.3f}"
        except ValueError:
            text = value
        tags = ", ".join(f"{k}={v}" for k, v in sorted(metric.items()))
        print(f"  {label:<38} {text:>10}  {tags}")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", required=True)
    p.add_argument("--window", default="5m", help="rate window for the latency and traffic queries")
    p.add_argument("--query", action="append", help="run this PromQL instead of the fixed set (repeatable)")
    args = p.parse_args()
    tok = token()
    items = [(q, q) for q in args.query] if args.query else [(label, q.format(w=args.window)) for label, q in QUERIES]
    failures = 0
    for label, promql in items:
        result, err = query(args.project, tok, promql)
        if err:
            failures += 1
            print(f"  {label:<38} ERROR {err}")
        else:
            show(label, result)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
