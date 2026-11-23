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

# Read-only checks of fleet-ops: rollouts, pods, the Gateway's status and
# address, the HTTPRoute, the health check and backend policies, the HPA, then
# tools/list, get_pod_status, and get_service_health for each service through
# the Gateway. The Gateway's address is
# internal, so the calls run from inside a fleet-ops-read pod with kubectl exec
# (the pod's own image has mcpload); nothing is created. Every step runs even
# if an earlier one fails.
# Usage: tools/smoke_fleet_ops.sh
set -uo pipefail
export PATH="$HOME/.local/bin:$PATH"

NS="fleet-ops"
fail=0
section() { printf '\n== %s\n' "$*"; }
# One line per condition, with its message, which carries the details of a
# failure (for example a GWCER error code).
conditions() { printf '%s' '{range '"$1"'}  {.type}={.status} ({.reason}): {.message}{"\n"}{end}'; }
# The last events for one object, newest last.
events() {
  kubectl -n "$NS" get events --field-selector "involvedObject.kind=$1,involvedObject.name=$2" \
    --sort-by=.lastTimestamp --request-timeout=20s 2>/dev/null | tail -n 8 || true
}

for d in fleet-ops-read fleet-ops-write; do
  section "rollout status deploy/$d"
  kubectl -n "$NS" rollout status "deploy/$d" --timeout=120s || fail=1
done

section "pods"
kubectl -n "$NS" get pods -o wide --request-timeout=20s || fail=1

section "Gateway mcp-internal"
kubectl -n "$NS" get gateway mcp-internal --request-timeout=20s || fail=1
kubectl -n "$NS" get gateway mcp-internal -o jsonpath="$(conditions '.status.conditions[*]')" --request-timeout=20s || fail=1
addr="$(kubectl -n "$NS" get gateway mcp-internal -o jsonpath='{.status.addresses[0].value}' --request-timeout=20s 2>/dev/null || true)"
echo "  address: ${addr:-<none yet>}"
echo "  events:"
events Gateway mcp-internal

section "HTTPRoute fleet-ops"
kubectl -n "$NS" get httproute fleet-ops -o jsonpath="$(conditions '.status.parents[*].conditions[*]')" --request-timeout=20s || fail=1
echo "  events:"
events HTTPRoute fleet-ops

section "health check and backend policies"
kubectl -n "$NS" get healthcheckpolicies,gcpbackendpolicies --request-timeout=20s || fail=1
kubectl -n "$NS" get healthcheckpolicies,gcpbackendpolicies --request-timeout=20s -o jsonpath='{range .items[*]}{.kind}/{.metadata.name}{"\n"}{range .status.conditions[*]}  {.type}={.status} ({.reason}): {.message}{"\n"}{end}{end}' || fail=1

section "HPA fleet-ops-read"
kubectl -n "$NS" get hpa fleet-ops-read --request-timeout=20s || fail=1

section "tools/list, get_pod_status and get_service_health through the Gateway (run in a fleet-ops-read pod)"
if [ -z "$addr" ]; then
  echo "  skipped: the Gateway has no address yet"
  fail=1
else
  kubectl -n "$NS" exec deploy/fleet-ops-read -c fleet-ops --request-timeout=60s -- \
    /app/mcpload smoke --url "http://$addr/mcp" || fail=1
fi

echo
if [ "$fail" -eq 0 ]; then echo "smoke-fleet-ops: ok"; else echo "smoke-fleet-ops: FAILED"; fi
exit "$fail"
