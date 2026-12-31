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

# Idempotent dual-track bootstrap:
#   - Track A (Existing cluster): reuses an existing `ate-system` install,
#     auto-detects its SUBSTRATE_VERSION, and ensures AR/IAM/kubectl-ate exist.
#   - Track B (Blank project): provisions a uniform-CPU GKE 1.37+ cluster,
#     installs Agent Substrate v1.1.0 with prebuilt ghcr.io images, and
#     downloads the SHA256-verified prebuilt kubectl-ate binary.

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: ${ENV_FILE} not found. Initialize .env with PROJECT_ID first." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a
CLUSTER_LOCATION="${CLUSTER_LOCATION:-$ZONE}"
SUBSTRATE_VERSION="${SUBSTRATE_VERSION:-v1.1.0}"
AR_REPO="${AR_REPO:-substrate-agents}"

set_env_var() {
  local key="$1"
  local val="$2"
  local tmp="${ENV_FILE}.tmp.$$"
  grep -v "^${key}=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$key" "$val" >> "$tmp"
  mv "$tmp" "$ENV_FILE"
}

install_kubectl_ate() {
  local ver="$1"
  local bin_dir="${HOME}/.local/bin"
  mkdir -p "$bin_dir"
  export PATH="${bin_dir}:${HOME}/go/bin:${PATH}"

  if command -v kubectl-ate >/dev/null 2>&1; then
    echo "==> kubectl-ate already installed at $(command -v kubectl-ate)"
    return 0
  fi

  local os arch
  os="$(uname -s | tr '[:upper:]' '[:lower:]')"
  arch="$(uname -m)"
  case "$arch" in
    x86_64) arch="amd64" ;;
    aarch64|arm64) arch="arm64" ;;
  esac

  local base_url="https://github.com/agent-substrate/substrate/releases/download/${ver}"
  local bin_name="kubectl-ate-${os}-${arch}"
  local tmp_dir="/tmp/kubectl-ate-dl.$$"
  mkdir -p "$tmp_dir"
  if curl -fsSL "${base_url}/${bin_name}" -o "${tmp_dir}/${bin_name}" \
    && curl -fsSL "${base_url}/${bin_name}.sha256" -o "${tmp_dir}/${bin_name}.sha256"; then
    (
      cd "$tmp_dir"
      if command -v sha256sum >/dev/null 2>&1; then
        sha256sum -c "${bin_name}.sha256"
      else
        shasum -a 256 -c "${bin_name}.sha256"
      fi
    )
    install -m 0755 "${tmp_dir}/${bin_name}" "${bin_dir}/kubectl-ate"
    rm -rf "$tmp_dir"
    echo "==> Installed prebuilt kubectl-ate (${ver}) to ${bin_dir}/kubectl-ate"
    return 0
  fi
  rm -rf "$tmp_dir"

  echo "==> Prebuilt binary unavailable for ${ver}/${os}-${arch}; building via go install..."
  rm -rf /tmp/substrate
  git clone --depth 1 --branch "$ver" \
    https://github.com/agent-substrate/substrate.git /tmp/substrate
  (cd /tmp/substrate && go install ./cmd/kubectl-ate)
  rm -rf /tmp/substrate
}

echo "==> [1/5] Enabling required Google Cloud APIs..."
gcloud services enable \
  container.googleapis.com \
  compute.googleapis.com \
  storage.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  aiplatform.googleapis.com \
  iam.googleapis.com \
  monitoring.googleapis.com \
  logging.googleapis.com \
  cloudtrace.googleapis.com \
  telemetry.googleapis.com \
  cloudresourcemanager.googleapis.com \
  serviceusage.googleapis.com \
  --project="$PROJECT_ID" --quiet

retry_iam() {
  local attempt
  for attempt in 1 2 3 4 5 6; do
    if "$@" >/dev/null; then
      return 0
    fi
    if [[ "$attempt" -eq 6 ]]; then
      return 1
    fi
    echo "WARN: IAM binding failed (attempt ${attempt}/6); retrying in 5s..." >&2
    sleep 5
  done
}

# Create Service Accounts before GKE cluster provisioning so GCP IAM propagation
# finishes in parallel with the multi-minute cluster creation.
SNAPSHOT_SA="ate-snapshot-transfer@${PROJECT_ID}.iam.gserviceaccount.com"
GEMINI_SA="agent-gemini-sa@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud iam service-accounts describe "$SNAPSHOT_SA" --project="$PROJECT_ID" >/dev/null 2>&1 || \
  gcloud iam service-accounts create ate-snapshot-transfer \
    --project="$PROJECT_ID" --display-name="Agent Substrate snapshot transfer" --quiet

gcloud iam service-accounts describe "$GEMINI_SA" --project="$PROJECT_ID" >/dev/null 2>&1 || \
  gcloud iam service-accounts create agent-gemini-sa \
    --project="$PROJECT_ID" --display-name="External Gemini token refresher" --quiet

EXISTING_ATE=false
if gcloud container clusters describe "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud container clusters get-credentials "$CLUSTER_NAME" \
    --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet
  if kubectl get deployment ate-api-server -n ate-system >/dev/null 2>&1; then
    EXISTING_ATE=true
  fi
fi

if [[ "$EXISTING_ATE" == "true" ]]; then
  echo "==> [2/5] Detected existing Agent Substrate installation in ${CLUSTER_NAME}; reusing cluster."
  set_env_var "REUSED_EXISTING_CLUSTER" "true"
  DETECTED_IMG="$(kubectl get deployment ate-api-server -n ate-system -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
  DETECTED_TAG=""
  case "$DETECTED_IMG" in
    *:v*)
      DETECTED_TAG="${DETECTED_IMG##*:}"
      DETECTED_TAG="${DETECTED_TAG%%@*}"
      ;;
  esac
  if [[ -n "$DETECTED_TAG" ]]; then
    SUBSTRATE_VERSION="$DETECTED_TAG"
    set_env_var "SUBSTRATE_VERSION" "$SUBSTRATE_VERSION"
    echo "==> Synced SUBSTRATE_VERSION=${SUBSTRATE_VERSION} from running ate-api-server."
  fi
else
  echo "==> [2/5] Provisioning uniform-CPU GKE Standard 1.37+ cluster (${CLUSTER_NAME})..."
  set_env_var "REUSED_EXISTING_CLUSTER" "false"
  if ! gcloud container clusters describe "$CLUSTER_NAME" \
    --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" >/dev/null 2>&1; then
    MACHINE_TYPE="${CLUSTER_MACHINE_TYPE:-c3-standard-4}"
    EXTRA_FLAGS=()
    if [[ "$MACHINE_TYPE" == n2-* ]]; then
      EXTRA_FLAGS+=(--min-cpu-platform="Intel Ice Lake")
    fi
    if ! gcloud container clusters create "$CLUSTER_NAME" \
      --project="$PROJECT_ID" \
      --location="$CLUSTER_LOCATION" \
      --release-channel=rapid \
      --cluster-version=1.37 \
      --machine-type="$MACHINE_TYPE" \
      --disk-type=pd-balanced \
      --disk-size=100 \
      --num-nodes=2 \
      --workload-pool="${PROJECT_ID}.svc.id.goog" \
      --enable-dataplane-v2 \
      --enable-managed-prometheus \
      --managed-otel-scope=COLLECTION_AND_INSTRUMENTATION_COMPONENTS \
      "${EXTRA_FLAGS[@]}" \
      --quiet; then
      echo "WARN: ${MACHINE_TYPE} unavailable; retrying with CPU-pinned n2-standard-4..."
      gcloud container clusters create "$CLUSTER_NAME" \
        --project="$PROJECT_ID" \
        --location="$CLUSTER_LOCATION" \
        --release-channel=rapid \
        --cluster-version=1.37 \
        --machine-type=n2-standard-4 \
        --min-cpu-platform="Intel Ice Lake" \
        --disk-type=pd-balanced \
        --disk-size=100 \
        --num-nodes=2 \
        --workload-pool="${PROJECT_ID}.svc.id.goog" \
        --enable-dataplane-v2 \
        --enable-managed-prometheus \
        --managed-otel-scope=COLLECTION_AND_INSTRUMENTATION_COMPONENTS \
        --quiet
    fi
  fi

  gcloud container clusters get-credentials "$CLUSTER_NAME" \
    --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet

  gcloud container clusters update "$CLUSTER_NAME" \
    --project="$PROJECT_ID" \
    --location="$CLUSTER_LOCATION" \
    --add-maintenance-exclusion-name=substrate-lab-freeze \
    --add-maintenance-exclusion-start="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --add-maintenance-exclusion-end="$(date -u -d '+2 days' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v+2d +%Y-%m-%dT%H:%M:%SZ)" \
    --add-maintenance-exclusion-scope=no_minor_or_node_upgrades \
    --quiet || true
fi

echo "==> [3/5] Ensuring Cloud Storage bucket, Artifact Registry, and IAM bindings..."
if [[ "$EXISTING_ATE" != "true" ]]; then
  if ! gcloud storage buckets describe "gs://${BUCKET_NAME}" --project="$PROJECT_ID" >/dev/null 2>&1; then
    gcloud storage buckets create "gs://${BUCKET_NAME}" \
      --project="$PROJECT_ID" \
      --location="$REGION" \
      --uniform-bucket-level-access \
      --quiet
  fi
fi

if ! gcloud artifacts repositories describe "$AR_REPO" \
  --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --repository-format=docker \
    --description="ADK agent containers for Agent Substrate" \
    --quiet
fi

if [[ "$EXISTING_ATE" != "true" ]]; then
  for MEMBER in \
    "serviceAccount:${SNAPSHOT_SA}" \
    "principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/ate-system/sa/ate-api-server"; do
    retry_iam gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" \
      --member="$MEMBER" --role="roles/storage.objectAdmin" --quiet
    retry_iam gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" \
      --member="$MEMBER" --role="roles/storage.bucketViewer" --quiet
  done

  retry_iam gcloud iam service-accounts add-iam-policy-binding "$SNAPSHOT_SA" \
    --project="$PROJECT_ID" \
    --member="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/ate-system/sa/ate-api-server" \
    --role="roles/iam.serviceAccountTokenCreator" --quiet
fi

retry_iam gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${GEMINI_SA}" \
  --role="roles/aiplatform.user" --condition=None --quiet

retry_iam gcloud iam service-accounts add-iam-policy-binding "$GEMINI_SA" \
  --project="$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_ID}.svc.id.goog[agent-secrets/gemini-token-refresher]" \
  --role="roles/iam.workloadIdentityUser" --quiet

retry_iam gcloud artifacts repositories add-iam-policy-binding "$AR_REPO" \
  --project="$PROJECT_ID" \
  --location="$REGION" \
  --member="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/ate-system/sa/atelet" \
  --role="roles/artifactregistry.reader" --quiet

if [[ "$EXISTING_ATE" != "true" ]]; then
  echo "==> [4/5] Installing Agent Substrate (${SUBSTRATE_VERSION}) with prebuilt images..."
  rm -rf /tmp/substrate
  git clone --depth 1 --branch "$SUBSTRATE_VERSION" \
    https://github.com/agent-substrate/substrate.git /tmp/substrate

  export CLUSTER_LOCATION
  export SNAPSHOT_TRANSFER_GSA_NAME="ate-snapshot-transfer"
  export SNAPSHOT_LOCATION="gs://${BUCKET_NAME}/"
  export ATE_INSTALL_CORDON_SYSTEM_INFRA_COMPONENTS="false"
  export ATE_ATENET_DATAPLANE="envoy"
  export ATE_CREDENTIAL_PROVIDER='{"name":"k8s.io"}'
  export ATE_INGRESS_ALLOWED_SPIFFE_IDS="spiffe://cluster.local/ns/ate-system/sa/atenet-client"
  export ATE_INSTALL_SANDBOX_CLASSES="gvisor"
  export NO_DEV_ENV="1"

  (
    cd /tmp/substrate
    go run ./cmd/ate-setup deploy ate-system \
      --image-repo ghcr.io/agent-substrate/substrate \
      --image-tag "$SUBSTRATE_VERSION" \
      --sandbox-classes=gvisor \
      --rollout-timeout 240s
  )
else
  echo "==> [4/5] Skipping ate-system installation (already running ${SUBSTRATE_VERSION})."
fi

echo "==> [5/5] Ensuring kubectl-ate CLI plugin is installed..."
install_kubectl_ate "$SUBSTRATE_VERSION"

echo "==> Bootstrap complete. Cluster=${CLUSTER_NAME}, Substrate=${SUBSTRATE_VERSION}, Reused=${EXISTING_ATE}"
