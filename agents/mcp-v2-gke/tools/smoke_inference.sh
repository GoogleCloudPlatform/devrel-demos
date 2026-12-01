#!/usr/bin/env bash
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

# Read-only checks for the model server: rollout status, the pod and its node, the
# last log lines, one short chat completion through a local port-forward, and the
# vLLM metrics Managed Service for Prometheus scrapes. It changes nothing in the cluster.
# Usage: tools/smoke_inference.sh
set -uo pipefail

NS="inference"
PORT="${SMOKE_PORT:-18000}"
MODEL="${SMOKE_MODEL:-google/gemma-4-E2B-it}"
fail=0
section() { printf '\n== %s\n' "$*"; }

section "rollout (waits up to 20 minutes: the first start downloads the model)"
if ! kubectl -n "$NS" rollout status deploy/gemma-serve --timeout=1200s; then
  kubectl -n "$NS" get pods -l app=gemma-serve -o wide
  kubectl -n "$NS" describe pods -l app=gemma-serve | sed -n '/^Events:/,$p' | tail -n 15
  echo
  echo "smoke-inference: FAILED (gemma-serve is not running; make diagnose-gpu shows why)"
  exit 1
fi

section "pod and node"
kubectl -n "$NS" get pods -l app=gemma-serve -o wide || fail=1
kubectl get nodes -l cloud.google.com/gke-accelerator=nvidia-l4 -o wide || true

section "last log lines"
kubectl -n "$NS" logs deploy/gemma-serve --tail=8 || true

section "chat completion through a port-forward on localhost:$PORT"
kubectl -n "$NS" port-forward svc/gemma-serve "$PORT:8000" >/dev/null 2>&1 &
pf=$!
trap 'kill "$pf" 2>/dev/null' EXIT
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -s -o /dev/null "http://127.0.0.1:$PORT/metrics"; then break; fi
  sleep 1
done
body="{\"model\": \"$MODEL\", \"messages\": [{\"role\": \"user\", \"content\": \"Say hello in five words.\"}], \"max_tokens\": 32}"
started="$(date +%s.%N)"
reply="$(curl -s -m 120 "http://127.0.0.1:$PORT/v1/chat/completions" -H 'Content-Type: application/json' -d "$body")"
ended="$(date +%s.%N)"
REPLY_JSON="$reply" STARTED="$started" ENDED="$ended" python3 - <<'PY' || fail=1
import json, os, sys
raw = os.environ["REPLY_JSON"]
try:
    data = json.loads(raw)
    text = data["choices"][0]["message"]["content"]
except Exception:
    print(f"  FAIL: unexpected reply: {raw[:300]}")
    sys.exit(1)
usage = data.get("usage", {})
print(f"  reply: {text.strip()[:120]!r}")
print(f"  tokens: prompt {usage.get('prompt_tokens')}, completion {usage.get('completion_tokens')}; "
      f"{float(os.environ['ENDED']) - float(os.environ['STARTED']):.1f}s")
PY

section "vLLM metrics (names Managed Service for Prometheus will store)"
metrics="$(curl -s -m 20 "http://127.0.0.1:$PORT/metrics")"
METRICS="$metrics" python3 - <<'PY' || fail=1
import os, sys
want = ["vllm:num_requests_running", "vllm:num_requests_waiting", "vllm:e2e_request_latency_seconds",
        "vllm:time_to_first_token_seconds", "vllm:kv_cache_usage_perc"]
names = {line.split("{")[0].split(" ")[0] for line in os.environ["METRICS"].splitlines() if line and not line.startswith("#")}
missing = 0
for w in want:
    present = any(n == w or n.startswith(w + "_") for n in names)
    missing += not present
    print(f"  {'ok  ' if present else 'MISSING'} {w}")
print(f"  {sum(1 for n in names if n.startswith('vllm:'))} vllm:* series in total")
sys.exit(1 if missing else 0)
PY

echo
if [ "$fail" -eq 0 ]; then echo "smoke-inference: ok"; else echo "smoke-inference: FAILED"; fi
exit "$fail"
