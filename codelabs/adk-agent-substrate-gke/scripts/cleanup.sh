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
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a
CLUSTER_LOCATION="${CLUSTER_LOCATION:-$ZONE}"

echo "==> [1/4] Stopping local proxies and removing Actors / namespaces..."
kill "$(cat /tmp/proxy-alice.pid 2>/dev/null || true)" \
     "$(cat /tmp/proxy-bob.pid 2>/dev/null || true)" 2>/dev/null || true

if command -v kubectl-ate >/dev/null 2>&1; then
  kubectl ate delete actor alice -a agent-lab 2>/dev/null || true
  kubectl ate delete actor bob -a agent-lab 2>/dev/null || true
  kubectl ate delete actor-template adk-notes-v1 -a agent-lab 2>/dev/null || true
  kubectl ate delete atespace agent-lab 2>/dev/null || true
fi

kubectl delete namespace agent-lab agent-secrets --ignore-not-found --wait=false 2>/dev/null || true

echo "==> [2/4] Removing ate-system so GKE releases the 500 GiB Postgres PersistentVolume..."
if [[ -d /tmp/substrate ]]; then
  (
    cd /tmp/substrate
    CLUSTER_LOCATION="$CLUSTER_LOCATION" NO_DEV_ENV=1 go run ./cmd/ate-setup delete ate-system
  ) || true
fi

timeout 180 bash -c 'until ! kubectl get pv 2>/dev/null | grep -q "data-postgres-0"; do sleep 3; done' || \
  echo "WARN: Timed out waiting for data-postgres-0 PV deletion; check orphaned disks below."

echo "==> [3/4] Deleting GKE cluster, buckets, Artifact Registry, and service accounts..."
gcloud container clusters delete "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet || true

gcloud storage rm --recursive "gs://${BUCKET_NAME}" --quiet || true
gcloud storage rm --recursive "gs://${PROJECT_ID}_cloudbuild" --quiet || true
gcloud storage rm --recursive "gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs" --quiet || true

gcloud artifacts repositories delete "$AR_REPO" \
  --location="$REGION" --project="$PROJECT_ID" --quiet || true

gcloud iam service-accounts delete "ate-snapshot-transfer@${PROJECT_ID}.iam.gserviceaccount.com" \
  --project="$PROJECT_ID" --quiet || true

gcloud iam service-accounts delete "agent-gemini-sa@${PROJECT_ID}.iam.gserviceaccount.com" \
  --project="$PROJECT_ID" --quiet || true

rm -rf /tmp/substrate /tmp/setup-gke.log /tmp/setup-gke.pid /tmp/proxy-*.log /tmp/proxy-*.pid

echo "==> [4/4] Checking for orphaned data-postgres-0 persistent disks..."
gcloud compute disks list --project="$PROJECT_ID" --filter="description~data-postgres-0"
echo "==> Cleanup finished."
