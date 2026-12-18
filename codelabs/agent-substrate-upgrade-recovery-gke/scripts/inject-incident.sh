#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Injects a realistic compound incident on actor `dev-carol` for Step 6 triage:
#   - Ensures `dev-carol` exists and has a durable snapshot to revert to.
#   - Corrupts `dev-carol`'s EgressPolicy (removes aiplatform.googleapis.com).
#   - Force-terminates the Worker Pod hosting `dev-carol` so it transitions to
#     ACTOR_STATE_CRASHED.
# Prints an incident ticket without revealing the dual root causes.

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ -f "$ENV_FILE" ]]; then
  set -a && source "$ENV_FILE" && set +a
fi
export PATH="${HOME}/.local/bin:${HOME}/go/bin:${PATH}"
ATESPACE="${ATESPACE:-triage-lab}"

TEMPLATE_NAME="triage-bot-v2"
if ! kubectl ate get actor-template "$TEMPLATE_NAME" -a "$ATESPACE" >/dev/null 2>&1; then
  TEMPLATE_NAME="triage-bot-v1"
fi

# Suspend any other active actors so the 1-slot WorkerPool can host dev-carol.
for OTHER in dev-alice dev-bob debug-clone; do
  if kubectl ate get actor "$OTHER" -a "$ATESPACE" >/dev/null 2>&1; then
    ST="$(kubectl ate get actor "$OTHER" -a "$ATESPACE" -o json | jq -r '.status.state // empty')"
    if [[ "$ST" == "ACTOR_STATE_RUNNING" ]]; then
      kubectl ate suspend actor "$OTHER" -a "$ATESPACE" --mode=sync >/dev/null
    fi
  fi
done

if ! kubectl ate get actor dev-carol -a "$ATESPACE" >/dev/null 2>&1; then
  kubectl ate create actor dev-carol --template="$TEMPLATE_NAME" -a "$ATESPACE" >/dev/null
fi

# Ensure dev-carol has a clean durable snapshot before we crash it.
CAROL_STATE="$(kubectl ate get actor dev-carol -a "$ATESPACE" -o json | jq -r '.status.state // empty')"
if [[ "$CAROL_STATE" == "ACTOR_STATE_CRASHED" ]]; then
  kubectl ate revert actor dev-carol -a "$ATESPACE" >/dev/null
fi
kubectl ate resume actor dev-carol -a "$ATESPACE" >/dev/null
kubectl ate suspend actor dev-carol -a "$ATESPACE" --mode=sync >/dev/null
kubectl ate resume actor dev-carol -a "$ATESPACE" >/dev/null

# 1. Replace dev-carol's EgressPolicy with a misconfigured rule.
kubectl ate delete egress-policy dev-carol -a "$ATESPACE" >/dev/null 2>&1 || true
kubectl ate create egress-policy dev-carol -a "$ATESPACE" -f - >/dev/null <<'YAML'
rules:
- https:
    hostnames:
    - misconfigured.example.invalid
    ports:
      numbers: [443]
YAML

# 2. Abruptly kill the Worker Pod hosting dev-carol to trigger ACTOR_STATE_CRASHED.
WORKER_POD="$(kubectl ate get actor dev-carol -a "$ATESPACE" -o json \
  | jq -r '.status.workerAssignment.workerPodName // .status.worker_assignment.worker_pod_name // empty')"
if [[ -z "$WORKER_POD" ]]; then
  WORKER_POD="$(kubectl get pods -n "$ATESPACE" -l ate.dev/worker-pool=warm-gvisor-triage -o jsonpath='{.items[0].metadata.name}')"
fi
WORKER_POD="${WORKER_POD##*/}"

kubectl delete pod "$WORKER_POD" -n "$ATESPACE" --grace-period=0 --force >/dev/null 2>&1 || true

for _ in $(seq 1 30); do
  ST="$(kubectl ate get actor dev-carol -a "$ATESPACE" -o json | jq -r '.status.state // empty')"
  if [[ "$ST" == "ACTOR_STATE_CRASHED" ]]; then
    break
  fi
  sleep 2
done

kubectl wait --for=condition=Ready pod -l ate.dev/worker-pool=warm-gvisor-triage \
  -n "$ATESPACE" --timeout=120s >/dev/null 2>&1 || true

cat <<EOF
======================================================================
[INCIDENT TICKET #INC-2026-042]
Affected actor : dev-carol (atespace: ${ATESPACE})
Symptom        : User reports dev-carol stopped responding and /chat
                 returns errors after a Worker Pod disruption.
Goal           : Diagnose ALL root causes across Kubernetes, Agent
                 Substrate, and EgressPolicy, then restore dev-carol
                 so POST /chat returns HTTP 200.
======================================================================
EOF
