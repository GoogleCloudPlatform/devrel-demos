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

# Removes benchmark namespaces, Actors, Atespace, and (optionally) the bench-workers GKE node pool.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"
bench_init_defaults

DELETE_NODEPOOL="${DELETE_NODEPOOL:-false}"

bench_init_ate_token "bench-cleanup"
trap bench_cleanup_trap EXIT

echo "Deleting Substrate actors, template, and atespace bench-substrate..."
bench_delete_substrate_actors
ate delete actor-template bench-coder-v1 -a bench-substrate 2>/dev/null || true
ate delete atespace bench-substrate 2>/dev/null || true

echo "Deleting benchmark namespaces and cluster-scoped RBAC..."
kubectl delete ns bench-k8s bench-substrate bench-infra --ignore-not-found --wait=true
kubectl delete clusterrole bench-driver-metrics-reader --ignore-not-found
kubectl delete clusterrolebinding bench-driver-metrics-reader --ignore-not-found

if [[ "${DELETE_NODEPOOL}" == "true" ]]; then
  SANDBOX_POOL="${SANDBOX_POOL:-bench-k8s-gvisor}"
  for np in "${POOL_NAME}" "${SANDBOX_POOL}"; do
    if gcloud container node-pools describe "${np}" \
      --project="${PROJECT_ID}" \
      --zone="${ZONE}" \
      --cluster="${CLUSTER}" >/dev/null 2>&1; then
      echo "Deleting fixed benchmark node pool '${np}'..."
      gcloud container node-pools delete "${np}" \
        --project="${PROJECT_ID}" \
        --zone="${ZONE}" \
        --cluster="${CLUSTER}" \
        --quiet
    fi
  done
else
  echo "Kept node pool '${POOL_NAME}'. Re-run with DELETE_NODEPOOL=true to delete it and stop billing."
fi
