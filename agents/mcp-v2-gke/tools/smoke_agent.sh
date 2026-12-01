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

# Checks of the SRE agent and Agent Sandbox: the agent's rollout and pod, the
# sandbox router, template and warm pool, then, inside the agent pod, whether
# the agent can list each MCP server's read tools and run a tiny program in a
# sandbox through its bridge (python -m sre_agent.checks smoke). That last
# step claims one sandbox from the warm pool and releases it; nothing else is
# created, and no model is called. Every step runs even if an earlier one fails.
# Usage: tools/smoke_agent.sh
set -uo pipefail
export PATH="$HOME/.local/bin:$PATH"

fail=0
section() { printf '\n== %s\n' "$*"; }

section "rollout status deploy/sre-agent"
kubectl -n agent rollout status deploy/sre-agent --timeout=120s || fail=1

section "agent pod"
kubectl -n agent get pods -l app.kubernetes.io/name=sre-agent -o wide --request-timeout=20s || fail=1

section "sandbox router"
kubectl -n sandbox rollout status deploy/sandbox-router --timeout=120s || fail=1

section "sandbox template, warm pool, sandboxes and claims"
kubectl -n sandbox get sandboxtemplates,sandboxwarmpools,sandboxes,sandboxclaims --request-timeout=20s || fail=1
kubectl -n sandbox get networkpolicies --request-timeout=20s || fail=1

section "MCP servers and a program through the bridge (run in the agent pod)"
kubectl -n agent exec deploy/sre-agent -c agent --request-timeout=300s -- python -m sre_agent.checks smoke || fail=1

echo
if [ "$fail" -eq 0 ]; then echo "smoke-agent: ok"; else echo "smoke-agent: FAILED"; fi
exit "$fail"
