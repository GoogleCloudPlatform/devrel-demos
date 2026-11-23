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

# Read-only status: cluster, node pools, nodes and the sample's workloads.
# Usage: infra/status.sh
set -uo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
require PROJECT_ID

section() { printf '\n== %s\n' "$*"; }

section "Cluster $CLUSTER"
gcloud container clusters describe "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
  --format="yaml(name,status,currentMasterVersion,releaseChannel.channel,addonsConfig.agentSandboxConfig,networkConfig.datapathProvider)" ||
  echo "  (no cluster yet)"

section "Node pools"
gcloud container node-pools list --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
  --format="table(name,config.machineType,config.accelerators[0].acceleratorType,config.sandboxConfig.type,autoscaling.maxNodeCount,status)" ||
  true

if kubectl version --request-timeout=10s >/dev/null 2>&1; then
  section "Nodes"
  kubectl get nodes -L cloud.google.com/gke-nodepool --request-timeout=20s
  section "Workloads"
  for ns in inference apps fleet-ops toolbox sandbox agent; do
    if kubectl get namespace "$ns" >/dev/null 2>&1; then
      echo "-- $ns"
      kubectl -n "$ns" get pods -o wide --request-timeout=20s
    fi
  done
  if kubectl get namespace fleet-ops >/dev/null 2>&1; then
    section "Gateway"
    kubectl -n fleet-ops get gateway,httproute --request-timeout=20s 2>/dev/null || true
  fi
else
  section "kubectl"
  echo "  cannot reach the cluster yet (run: gcloud container clusters get-credentials $CLUSTER --location=$ZONE --project=\$PROJECT_ID --dns-endpoint)"
fi
