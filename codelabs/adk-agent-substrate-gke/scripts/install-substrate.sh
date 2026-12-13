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

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: ${ENV_FILE} not found. Copy .env.example to .env and populate PROJECT_ID first." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a

if [[ ! -d /tmp/substrate ]]; then
  git clone --depth 1 --branch "$SUBSTRATE_VERSION" \
    https://github.com/agent-substrate/substrate.git /tmp/substrate
fi

export CLUSTER_LOCATION="${CLUSTER_LOCATION:-$ZONE}"
export SNAPSHOT_TRANSFER_GSA_NAME="ate-snapshot-transfer"
export SNAPSHOT_LOCATION="gs://${BUCKET_NAME}/"
export ATE_INSTALL_CORDON_SYSTEM_INFRA_COMPONENTS="false"
export ATE_ATENET_DATAPLANE="envoy"
export ATE_CREDENTIAL_PROVIDER='{"name":"k8s.io"}'
export ATE_INGRESS_ALLOWED_SPIFFE_IDS="spiffe://cluster.local/ns/ate-system/sa/atenet-client"
export ATE_INSTALL_SANDBOX_CLASSES="gvisor"
export NO_DEV_ENV="1"

echo "==> [1/2] Deploying ate-system (${SUBSTRATE_VERSION}) with prebuilt images..."
(
  cd /tmp/substrate
  go run ./cmd/ate-setup deploy ate-system \
    --image-repo ghcr.io/agent-substrate/substrate \
    --image-tag "$SUBSTRATE_VERSION" \
    --rollout-timeout 240s
)

echo "==> [2/2] Installing kubectl-ate plugin..."
(
  cd /tmp/substrate
  go install ./cmd/kubectl-ate
)

echo "==> Agent Substrate installation complete."
