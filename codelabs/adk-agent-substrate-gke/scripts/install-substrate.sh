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

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

rm -rf /tmp/substrate
git clone --depth 1 --branch "$SUBSTRATE_VERSION" \
  https://github.com/agent-substrate/substrate.git /tmp/substrate

if [[ "$SUBSTRATE_VERSION" == "v1.1.0" ]]; then
  PINNED_SUBSTRATE_SHA="16a64bfcacc70d0c151d3a4be810fe87632f34a5"
  ACTUAL_SHA="$(git -C /tmp/substrate rev-parse HEAD)"
  if [[ "$ACTUAL_SHA" != "$PINNED_SUBSTRATE_SHA" ]]; then
    echo "ERROR: /tmp/substrate commit ${ACTUAL_SHA} does not match pinned ${PINNED_SUBSTRATE_SHA}." >&2
    exit 1
  fi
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

ATE_SETUP_BIN="/tmp/ate-setup"
trap 'rm -f "${ATE_SETUP_BIN:-}" "${KUBECTL_ATE_TMP:-}" "${KUBECTL_ATE_SHA_TMP:-}"' EXIT

echo "==> [1/3] Building ate-setup CLI (first run downloads Go toolchain & modules, ~1-2 min)..."
(
  cd /tmp/substrate
  go build -v -o "${ATE_SETUP_BIN}" ./cmd/ate-setup
)

echo "==> [2/3] Deploying ate-system (${SUBSTRATE_VERSION}) with prebuilt images..."
(
  cd /tmp/substrate
  "${ATE_SETUP_BIN}" deploy ate-system \
    --image-repo ghcr.io/agent-substrate/substrate \
    --image-tag "$SUBSTRATE_VERSION" \
    --rollout-timeout 600s
)

echo "==> [3/3] Installing prebuilt kubectl-ate plugin (${SUBSTRATE_VERSION})..."
OS="$(uname -s | tr '[:upper:]' '[:lower:]')"
ARCH="$(uname -m)"
case "${ARCH}" in
  x86_64|amd64) ARCH="amd64" ;;
  aarch64|arm64) ARCH="arm64" ;;
  *)
    echo "ERROR: Unsupported architecture: ${ARCH}" >&2
    exit 1
    ;;
esac

TARGET="${OS}-${ARCH}"
RELEASE_BASE="https://github.com/agent-substrate/substrate/releases/download/${SUBSTRATE_VERSION}"
KUBECTL_ATE_TMP="/tmp/kubectl-ate-${TARGET}"
KUBECTL_ATE_SHA_TMP="/tmp/kubectl-ate-${TARGET}.sha256"

if curl -fsSL "${RELEASE_BASE}/kubectl-ate-${TARGET}" -o "${KUBECTL_ATE_TMP}" \
  && curl -fsSL "${RELEASE_BASE}/kubectl-ate-${TARGET}.sha256" -o "${KUBECTL_ATE_SHA_TMP}"; then
  EXPECTED_SHA="$(awk '{print $1}' "${KUBECTL_ATE_SHA_TMP}" | tr -d '\r' | tr '[:upper:]' '[:lower:]')"
  if [[ "$SUBSTRATE_VERSION" == "v1.1.0" ]]; then
    case "${TARGET}" in
      linux-amd64)  PINNED_SHA="249ad8d16424c61bc03a941f47212de70288a212407b95084d058532bced320e" ;;
      linux-arm64)  PINNED_SHA="82f06112165fc7256b7721fbced6b10bce70caa815ff6e85c4d34e52cc0aeca0" ;;
      darwin-amd64) PINNED_SHA="1491a704dbf2d28afc61edcd82b2c2debed9116d32dd54eadbb5982e134de58a" ;;
      darwin-arm64) PINNED_SHA="8cc3c176094a0f5654f961a357666286496032720862b690f69065e5f9a5f25d" ;;
      *)            PINNED_SHA="" ;;
    esac
    if [[ -n "$PINNED_SHA" && "$EXPECTED_SHA" != "$PINNED_SHA" ]]; then
      echo "ERROR: kubectl-ate checksum ${EXPECTED_SHA} does not match pinned ${PINNED_SHA}." >&2
      exit 1
    fi
  fi
  if command -v sha256sum >/dev/null 2>&1; then
    echo "${EXPECTED_SHA}  ${KUBECTL_ATE_TMP}" | sha256sum -c -
  else
    echo "${EXPECTED_SHA}  ${KUBECTL_ATE_TMP}" | shasum -a 256 -c -
  fi
  mkdir -p "${HOME}/.local/bin"
  install -m 0755 "${KUBECTL_ATE_TMP}" "${HOME}/.local/bin/kubectl-ate"
else
  echo "WARN: Prebuilt kubectl-ate binary unavailable for ${SUBSTRATE_VERSION} (${TARGET}); building from source..."
  (
    cd /tmp/substrate
    GOBIN="${HOME}/.local/bin" go install ./cmd/kubectl-ate
  )
fi

echo "==> Agent Substrate installation complete."
