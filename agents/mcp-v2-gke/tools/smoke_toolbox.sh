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

# Read-only checks of MCP Toolbox: rollout, pods, the HTTPRoute on the
# internal Gateway, the health check and backend policies (each condition with
# its message), then tools/list and one search_runbooks call through the
# Gateway. The Gateway's address is internal, so the calls run from inside a
# fleet-ops-read pod with kubectl exec (its fleet image has mcpload; Toolbox's
# NetworkPolicy admits only the Gateway, so the request takes the same path an
# agent's would). Nothing is created. Every step runs even if an earlier one
# fails.
# Usage: [TOOLBOX_ROUTE=rewrite|prefix] tools/smoke_toolbox.sh
set -uo pipefail
# shellcheck source=SCRIPTDIR/../infra/lib.sh
. "$(dirname "$0")/../infra/lib.sh"
export PATH="$HOME/.local/bin:$PATH"

NS="toolbox"
fail=0
section() { printf '\n== %s\n' "$*"; }
# One line per condition, with its message, which carries the details of a
# failure (for example a GWCER error code).
conditions() { printf '%s' '{range '"$1"'}  {.type}={.status} ({.reason}): {.message}{"\n"}{end}'; }
# The last events for one object, newest last.
events() {
  kubectl -n "$1" get events --field-selector "involvedObject.kind=$2,involvedObject.name=$3" \
    --sort-by=.lastTimestamp --request-timeout=20s 2>/dev/null | tail -n 8 || true
}

section "rollout status deploy/toolbox"
kubectl -n "$NS" rollout status deploy/toolbox --timeout=120s || fail=1

section "pods"
kubectl -n "$NS" get pods -l app=toolbox -o wide --request-timeout=20s || fail=1

section "HTTPRoute toolbox"
kubectl -n "$NS" get httproute toolbox --request-timeout=20s \
  -o jsonpath='  {.spec.rules[0].matches[0].path.type} {.spec.rules[0].matches[0].path.value} -> rewrite to: {.spec.rules[0].filters[0].urlRewrite.path.replacePrefixMatch}{"\n"}' || fail=1
kubectl -n "$NS" get httproute toolbox -o jsonpath="$(conditions '.status.parents[*].conditions[*]')" --request-timeout=20s || fail=1
echo "  events:"
events "$NS" HTTPRoute toolbox

section "Gateway mcp-internal (fleet-ops)"
kubectl -n fleet-ops get gateway mcp-internal -o jsonpath="$(conditions '.status.conditions[*]')" --request-timeout=20s || fail=1
addr="$(kubectl -n fleet-ops get gateway mcp-internal -o jsonpath='{.status.addresses[0].value}' --request-timeout=20s 2>/dev/null || true)"
echo "  address: ${addr:-<none yet>}"
allowed="$(kubectl -n "$NS" get deploy toolbox -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="GATEWAY_HOST")].value}' --request-timeout=20s 2>/dev/null || true)"
echo "  Toolbox accepts the Host header: ${allowed:-<unknown>}"
if [ -n "$addr" ] && [ -n "$allowed" ] && [ "$addr" != "$allowed" ]; then
  echo "  the Gateway address differs from the host Toolbox accepts; run make deploy-toolbox again"
  fail=1
fi

section "health check and backend policies"
kubectl -n "$NS" get healthcheckpolicies,gcpbackendpolicies --request-timeout=20s || fail=1
kubectl -n "$NS" get healthcheckpolicies,gcpbackendpolicies --request-timeout=20s -o jsonpath='{range .items[*]}{.kind}/{.metadata.name}{"\n"}{range .status.conditions[*]}  {.type}={.status} ({.reason}): {.message}{"\n"}{end}{end}' || fail=1

section "tools/list and search_runbooks through the Gateway at $TOOLBOX_PATH (run in a fleet-ops-read pod)"
if [ -z "$addr" ]; then
  echo "  skipped: the Gateway has no address yet"
  fail=1
else
  out="$(kubectl -n fleet-ops exec deploy/fleet-ops-read -c fleet-ops --request-timeout=60s -- \
    /app/mcpload toolbox-smoke --url "http://$addr$TOOLBOX_PATH" 2>&1)" || fail=1
  printf '%s\n' "$out"
  case "$out" in
    *"usage: mcpload smoke|s1|s2 "*)
      echo "  the fleet-ops-read pods run a fleet image without toolbox-smoke; run make images, then make deploy-fleet-ops"
      ;;
  esac
fi

echo
if [ "$fail" -eq 0 ]; then echo "smoke-toolbox: ok"; else echo "smoke-toolbox: FAILED"; fi
exit "$fail"
