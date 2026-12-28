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

# Ordered teardown for agent-substrate-coding-fleet-gke:
#   1. Stops local port-forwards and deletes temp JWKS / fleet report files.
#   2. Deletes Google Cloud WIF OIDC provider, Workload Identity Pool, and the
#      protected GCS patch artifacts bucket.
#   3. Deletes all coding-fleet Actors, templates, Atespace, namespace, and
#      ComputeClass/substrate-microvm (reclaiming the nested-virt KVM node).
#   4. When REUSED_EXISTING_CLUSTER=false (or --full-cluster), deletes ate-system
#      and waits for the 500 GiB data-postgres-0 PV to release BEFORE deleting
#      the GKE cluster, snapshot & microVM asset buckets, AR repo, and IAM SA.
#   5. Verifies zero orphaned data-postgres-0 Persistent Disks remain.

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a
export PATH="${HOME}/.local/bin:${HOME}/go/bin:${PATH}"
CLUSTER_LOCATION="${CLUSTER_LOCATION:-$ZONE}"
ATESPACE="${ATESPACE:-coding-fleet}"
ASSET_BUCKET_NAME="${ASSET_BUCKET_NAME:-${BUCKET_NAME}-assets}"
PATCH_BUCKET_NAME="${PATCH_BUCKET_NAME:-ate-patches-${PROJECT_ID}}"
WIF_POOL_ID="${WIF_POOL_ID:-substrate-fleet-pool}"
WIF_PROVIDER_ID="${WIF_PROVIDER_ID:-ate-idp-oidc}"

FULL_CLUSTER="auto"
for arg in "$@"; do
  case "$arg" in
    --full-cluster) FULL_CLUSTER="true" ;;
    --keep-cluster) FULL_CLUSTER="false" ;;
  esac
done
if [[ "$FULL_CLUSTER" == "auto" ]]; then
  if [[ "${REUSED_EXISTING_CLUSTER:-false}" == "true" ]]; then
    FULL_CLUSTER="false"
  else
    FULL_CLUSTER="true"
  fi
fi

echo "==> [1/6] Stopping local port-forwards and removing temporary files..."
for pidfile in /tmp/coding-fleet-gw.pid /tmp/pr-gate-pf.pid; do
  if [[ -f "$pidfile" ]]; then
    kill "$(cat "$pidfile" 2>/dev/null || true)" 2>/dev/null || true
    rm -f "$pidfile"
  fi
done
rm -f /tmp/coding-fleet-gw.log /tmp/ate-jwks.json /tmp/fleet-report.json

echo "==> [2/6] Removing Workload Identity Pool/Provider and patch artifacts bucket..."
gcloud iam workload-identity-pools providers delete "$WIF_PROVIDER_ID" \
  --project="$PROJECT_ID" \
  --location=global \
  --workload-identity-pool="$WIF_POOL_ID" \
  --quiet 2>/dev/null || true

gcloud iam workload-identity-pools delete "$WIF_POOL_ID" \
  --project="$PROJECT_ID" \
  --location=global \
  --quiet 2>/dev/null || true

gcloud storage rm --recursive "gs://${PATCH_BUCKET_NAME}" --quiet 2>/dev/null || true

if gcloud container clusters describe "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud container clusters get-credentials "$CLUSTER_NAME" \
    --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet || true

  echo "==> [3/6] Removing coding-fleet Actors, templates, Atespace, namespace, and ComputeClass..."
  if command -v kubectl-ate >/dev/null 2>&1; then
    for actor in coder-inc-201 coder-inc-202 coder-inc-203 gvisor-smoke; do
      kubectl ate suspend actor "$actor" -a "$ATESPACE" --mode=async >/dev/null 2>&1 || true
      kubectl ate delete actor "$actor" -a "$ATESPACE" >/dev/null 2>&1 || true
    done
    kubectl ate delete actor-template triage-bot-v3-coder -a "$ATESPACE" >/dev/null 2>&1 || true
    kubectl ate delete actor-template triage-bot-v3-gvisor -a "$ATESPACE" >/dev/null 2>&1 || true
    kubectl ate delete access-policy -a "$ATESPACE" >/dev/null 2>&1 || true
    kubectl ate delete atespace "$ATESPACE" >/dev/null 2>&1 || true
  fi

  kubectl delete namespace "$ATESPACE" --ignore-not-found --wait=false 2>/dev/null || true
  kubectl delete computeclass substrate-microvm --ignore-not-found 2>/dev/null || true

  if [[ "$FULL_CLUSTER" != "true" ]]; then
    echo "==> Removed ${ATESPACE}, WIF resources, and substrate-microvm ComputeClass; kept cluster ${CLUSTER_NAME}."
    exit 0
  fi

  echo "==> [4/6] Removing ate-system so GKE releases the 500 GiB Postgres PersistentVolume..."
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
    kubectl delete namespace ate-system --ignore-not-found --wait=false 2>/dev/null || true
  fi

  timeout 180 bash -c 'until PV_OUT="$(kubectl get pv 2>/dev/null)" && ! grep -q "data-postgres-0" <<<"$PV_OUT"; do sleep 3; done' || \
    echo "WARN: Timed out waiting for data-postgres-0 PV deletion; check orphaned disks below."
else
  if [[ "$FULL_CLUSTER" != "true" ]]; then
    echo "==> Cluster ${CLUSTER_NAME} not found; local & WIF cleanup complete."
    exit 0
  fi
  echo "==> [3/6] Cluster ${CLUSTER_NAME} not found; skipping in-cluster teardown."
fi

echo "==> [5/6] Deleting GKE cluster, buckets, Artifact Registry, and service accounts..."
gcloud container clusters delete "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet || true

gcloud storage rm --recursive "gs://${BUCKET_NAME}" --quiet || true
gcloud storage rm --recursive "gs://${ASSET_BUCKET_NAME}" --quiet || true
gcloud storage rm --recursive "gs://${PROJECT_ID}_cloudbuild" --quiet || true
gcloud storage rm --recursive "gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs" --quiet || true

gcloud artifacts repositories delete "$AR_REPO" \
  --location="$REGION" --project="$PROJECT_ID" --quiet || true

gcloud iam service-accounts delete "ate-snapshot-transfer@${PROJECT_ID}.iam.gserviceaccount.com" \
  --project="$PROJECT_ID" --quiet || true

rm -rf /tmp/substrate
rm -f "${HOME}/.cache/ate-setup/installs/gke_${PROJECT_ID}_${CLUSTER_LOCATION}_${CLUSTER_NAME}.yaml"

echo "==> [6/6] Checking for orphaned data-postgres-0 persistent disks..."
ORPHAN_DISKS="$(gcloud compute disks list --project="$PROJECT_ID" --format=json \
  | jq -r '.[] | select((.description // "") | contains("data-postgres-0")) | [.name, (.zone | split("/") | last), "\(.sizeGb)GB", .status] | @tsv')"
if [[ -n "$ORPHAN_DISKS" ]]; then
  printf "NAME\tZONE\tSIZE\tSTATUS\n%s\n" "$ORPHAN_DISKS"
else
  echo "No orphaned data-postgres-0 disks found."
fi
echo "==> Cleanup finished."
