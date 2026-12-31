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
CLUSTER_LOCATION="${CLUSTER_LOCATION:-$ZONE}"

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

echo "==> [1/6] Enabling required Google Cloud APIs..."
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

echo "==> [2/6] Creating GKE Standard 1.37+ cluster (if absent)..."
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
    echo "WARN: ${MACHINE_TYPE} failed; retrying with CPU-pinned n2-standard-4..."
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

echo "==> [3/6] Adding 48-hour node upgrade exclusion..."
gcloud container clusters update "$CLUSTER_NAME" \
  --project="$PROJECT_ID" \
  --location="$CLUSTER_LOCATION" \
  --add-maintenance-exclusion-name=substrate-lab-freeze \
  --add-maintenance-exclusion-start="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --add-maintenance-exclusion-end="$(date -u -d '+2 days' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v+2d +%Y-%m-%dT%H:%M:%SZ)" \
  --add-maintenance-exclusion-scope=no_minor_or_node_upgrades \
  --quiet || true

echo "==> [4/6] Creating Cloud Storage snapshot bucket (if absent)..."
if ! gcloud storage buckets describe "gs://${BUCKET_NAME}" \
  --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${BUCKET_NAME}" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --uniform-bucket-level-access \
    --quiet
fi

echo "==> [5/6] Creating Artifact Registry repository (if absent)..."
if ! gcloud artifacts repositories describe "$AR_REPO" \
  --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --repository-format=docker \
    --description="ADK agent containers for Agent Substrate" \
    --quiet
fi

echo "==> [6/6] Configuring IAM and Workload Identity bindings..."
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

echo "==> GKE cluster and cloud prerequisites are ready."
