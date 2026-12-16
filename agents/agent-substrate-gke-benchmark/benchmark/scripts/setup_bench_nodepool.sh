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

# Creates a fixed-size, isolated 3 x c3-standard-4 GKE node pool (autoscaling OFF).
#   Default (GKE_SANDBOX=false): creates 'bench-workers' tainted ate.dev/sandboxClass=gvisor:NoSchedule
#     (which atelet natively tolerates) and labeled bench-pool=workers.
#   With GKE_SANDBOX=true: creates 'bench-k8s-gvisor' with --sandbox type=gvisor and
#     labeled bench-pool=k8s-gvisor for gVisor-to-gVisor parity on Arms A1 & A2.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"
bench_init_defaults

GKE_SANDBOX="${GKE_SANDBOX:-false}"
if [[ -z "${NODE_SERVICE_ACCOUNT:-}" ]]; then
  # Auto-detect a custom node service account from existing pools on the cluster;
  # omit --service-account when unset or "default" so GKE uses the project's
  # default Compute Engine service account on operator-installed clusters.
  NODE_SERVICE_ACCOUNT="$(gcloud container node-pools list \
    --project="${PROJECT_ID}" \
    --zone="${ZONE}" \
    --cluster="${CLUSTER}" \
    --format='value(config.serviceAccount)' 2>/dev/null \
    | grep -v -E '^(default)?$' | head -n 1 || true)"
fi
SA_ARGS=()
if [[ -n "${NODE_SERVICE_ACCOUNT:-}" && "${NODE_SERVICE_ACCOUNT}" != "default" ]]; then
  SA_ARGS=(--service-account="${NODE_SERVICE_ACCOUNT}")
fi

if [[ "${GKE_SANDBOX}" == "true" ]]; then
  SANDBOX_POOL="${SANDBOX_POOL:-bench-k8s-gvisor}"
  echo "Creating fixed-size GKE Sandbox pool '${SANDBOX_POOL}' (${NODE_COUNT} x ${MACHINE_TYPE}, --sandbox type=gvisor, autoscaling OFF)..."
  gcloud container node-pools create "${SANDBOX_POOL}" \
    --project="${PROJECT_ID}" \
    --zone="${ZONE}" \
    --cluster="${CLUSTER}" \
    --machine-type="${MACHINE_TYPE}" \
    --num-nodes="${NODE_COUNT}" \
    --no-enable-autoscaling \
    --sandbox="type=gvisor" \
    ${SA_ARGS[@]+"${SA_ARGS[@]}"} \
    --scopes="https://www.googleapis.com/auth/cloud-platform" \
    --node-labels="bench-pool=k8s-gvisor" \
    --workload-metadata=GKE_METADATA

  echo "Waiting for GKE Sandbox nodes to become Ready..."
  kubectl wait --for=condition=Ready node -l bench-pool=k8s-gvisor --timeout=300s
  kubectl get nodes -l bench-pool=k8s-gvisor -o wide
else
  echo "Creating fixed-size benchmark node pool '${POOL_NAME}' (${NODE_COUNT} x ${MACHINE_TYPE}, autoscaling OFF)..."
  gcloud container node-pools create "${POOL_NAME}" \
    --project="${PROJECT_ID}" \
    --zone="${ZONE}" \
    --cluster="${CLUSTER}" \
    --machine-type="${MACHINE_TYPE}" \
    --num-nodes="${NODE_COUNT}" \
    --no-enable-autoscaling \
    ${SA_ARGS[@]+"${SA_ARGS[@]}"} \
    --scopes="https://www.googleapis.com/auth/cloud-platform" \
    --node-labels="bench-pool=workers" \
    --node-taints="ate.dev/sandboxClass=gvisor:NoSchedule" \
    --workload-metadata=GKE_METADATA

  echo "Waiting for nodes and atelet DaemonSet pods to become Ready..."
  kubectl wait --for=condition=Ready node -l bench-pool=workers --timeout=300s
  kubectl -n ate-system rollout status ds/atelet --timeout=180s
  kubectl get nodes -l bench-pool=workers -o wide
fi
