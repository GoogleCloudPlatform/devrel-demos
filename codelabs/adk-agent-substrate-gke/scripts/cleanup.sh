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

if gcloud container clusters describe "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud container clusters get-credentials "$CLUSTER_NAME" \
    --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet || true

  if command -v kubectl-ate >/dev/null 2>&1; then
    kubectl ate delete actor alice -a agent-lab 2>/dev/null || true
    kubectl ate delete actor bob -a agent-lab 2>/dev/null || true
    kubectl ate delete actor-template adk-notes-v1 -a agent-lab 2>/dev/null || true
    kubectl ate delete atespace agent-lab 2>/dev/null || true
  fi

  kubectl delete namespace agent-lab agent-secrets --ignore-not-found --wait=false 2>/dev/null || true

  echo "==> [2/4] Removing ate-system so GKE releases the 500 GiB Postgres PersistentVolume..."
  DELETED_ATE=false
  if [[ -d /tmp/substrate ]]; then
    if (
      cd /tmp/substrate
      CLUSTER_LOCATION="$CLUSTER_LOCATION" NO_DEV_ENV=1 go run ./cmd/ate-setup delete ate-system
    ); then
      DELETED_ATE=true
    fi
  fi

  if [[ "$DELETED_ATE" != "true" ]]; then
    echo "WARN: /tmp/substrate missing or ate-setup failed; deleting ate-system namespace directly..."
    kubectl delete namespace ate-system --ignore-not-found --wait=false 2>/dev/null || true
  fi

  timeout 180 bash -c 'until PV_OUT="$(kubectl get pv 2>/dev/null)" && ! grep -q "data-postgres-0" <<<"$PV_OUT"; do sleep 3; done' || \
    echo "WARN: Timed out waiting for data-postgres-0 PV deletion; check orphaned disks below."
else
  echo "==> [2/4] Cluster ${CLUSTER_NAME} not found; skipping in-cluster teardown."
fi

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

gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:agent-gemini-sa@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user" \
  --condition=None --quiet >/dev/null || true

gcloud iam service-accounts delete "agent-gemini-sa@${PROJECT_ID}.iam.gserviceaccount.com" \
  --project="$PROJECT_ID" --quiet || true

rm -rf /tmp/substrate /tmp/setup-gke.log /tmp/setup-gke.pid /tmp/proxy-*.log /tmp/proxy-*.pid
rm -f "${HOME}/.cache/ate-setup/installs/gke_${PROJECT_ID}_${CLUSTER_LOCATION}_${CLUSTER_NAME}.yaml"

echo "==> [4/4] Checking for orphaned data-postgres-0 persistent disks..."
ORPHAN_DISKS="$(gcloud compute disks list --project="$PROJECT_ID" --format=json \
  | jq -r '.[] | select((.description // "") | contains("data-postgres-0")) | [.name, (.zone | split("/") | last), "\(.sizeGb)GB", .status] | @tsv')"
if [[ -n "$ORPHAN_DISKS" ]]; then
  printf "NAME\tZONE\tSIZE\tSTATUS\n%s\n" "$ORPHAN_DISKS"
else
  echo "No orphaned data-postgres-0 disks found."
fi
echo "==> Cleanup finished."
