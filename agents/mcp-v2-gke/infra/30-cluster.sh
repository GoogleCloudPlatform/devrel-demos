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

# The GKE Standard cluster: private nodes, Dataplane V2 (NetworkPolicy), the Gateway API,
# Managed Service for Prometheus and Managed OpenTelemetry. Then three node pools:
# the default pool, a gVisor pool for Agent Sandbox, and one L4 GPU node for vLLM.
# Usage: [DRY_RUN=1] infra/30-cluster.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

version_args=()
if [ -n "$CLUSTER_VERSION" ]; then version_args=(--cluster-version="$CLUSTER_VERSION"); fi

if exists gcloud container clusters describe "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --format="value(name)"; then
  log "cluster $CLUSTER exists"
else
  run gcloud container clusters create "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
    --release-channel=rapid "${version_args[@]}" --workload-pool="$PROJECT_ID.svc.id.goog" \
    --network="$NETWORK" --subnetwork="$NODE_SUBNET" --enable-ip-alias --enable-private-nodes --enable-dns-access \
    --enable-dataplane-v2 --gateway-api=standard --enable-managed-prometheus \
    --managed-otel-scope=COLLECTION_AND_INSTRUMENTATION_COMPONENTS \
    --machine-type=e2-standard-4 --num-nodes=3 --labels="$LABELS" --quiet
fi

# Agent Sandbox runs on a gVisor node pool, never on the default pool.
if exists gcloud container node-pools describe gvisor --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --format="value(name)"; then
  log "node pool gvisor exists"
else
  run gcloud container node-pools create gvisor --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
    --machine-type=e2-standard-4 --num-nodes=1 --image-type=cos_containerd --sandbox=type=gvisor --quiet
fi

sandbox_enabled=""
if [ "$DRY_RUN" != "1" ]; then
  sandbox_enabled="$(gcloud container clusters describe "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
    --format="value(addonsConfig.agentSandboxConfig.enabled)" 2>/dev/null || true)"
fi
if [ "${sandbox_enabled,,}" = "true" ]; then
  log "Agent Sandbox is enabled"
else
  run gcloud container clusters update "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --enable-agent-sandbox --quiet
fi

# One L4 node for vLLM, created empty: the cluster autoscaler adds the node when the
# model server is deployed and removes it after the model server is gone. The pool may
# use every zone in L4_ZONES (at most one node in total), and location policy ANY lets
# the autoscaler take whichever zone has capacity.
if exists gcloud container node-pools describe l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --format="value(name)"; then
  log "node pool l4 exists (infra/35-l4-zones.sh changes its zones)"
else
  run gcloud container node-pools create l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
    --machine-type=g2-standard-8 --accelerator=type=nvidia-l4,count=1,gpu-driver-version=latest \
    --node-locations="$L4_ZONES" --num-nodes=0 --enable-autoscaling --total-min-nodes=0 --total-max-nodes=1 \
    --location-policy=ANY --quiet
fi

run gcloud container clusters get-credentials "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --dns-endpoint
