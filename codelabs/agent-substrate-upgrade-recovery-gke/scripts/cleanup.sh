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

# Ordered teardown for agent-substrate-upgrade-recovery-gke.
# By default:
#   - Always removes local proxies, gateway, and all `triage-lab` resources.
#   - Deletes `ate-system`, GKE cluster, buckets, AR repo, and IAM accounts
#     ONLY when this lab provisioned the cluster (REUSED_EXISTING_CLUSTER=false)
#     or when `--full-cluster` is explicitly passed.
#   - Pass `--keep-cluster` to preserve the cluster even on a standalone run.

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
ATESPACE="${ATESPACE:-triage-lab}"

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

echo "==> [1/4] Stopping local proxies and idle gateway..."
for pidfile in /tmp/triage-proxy-*.pid /tmp/triage-gateway.pid /tmp/router-statusz.pid; do
  if [[ -f "$pidfile" ]]; then
    kill "$(cat "$pidfile" 2>/dev/null || true)" 2>/dev/null || true
    rm -f "$pidfile"
  fi
done
rm -f /tmp/triage-viewer.token /tmp/triage-proxy-*.log /tmp/triage-gateway.log /tmp/bootstrap.log /tmp/bootstrap.pid

if gcloud container clusters describe "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud container clusters get-credentials "$CLUSTER_NAME" \
    --location="$CLUSTER_LOCATION" --project="$PROJECT_ID" --quiet || true

  if command -v kubectl-ate >/dev/null 2>&1; then
    for actor in dev-alice dev-bob dev-carol debug-clone; do
      kubectl ate delete actor "$actor" -a "$ATESPACE" 2>/dev/null || true
    done
    kubectl ate delete tag pre-v2-upgrade -a "$ATESPACE" 2>/dev/null || true
    kubectl ate delete actor-template triage-bot-v2 -a "$ATESPACE" 2>/dev/null || true
    kubectl ate delete actor-template triage-bot-v1 -a "$ATESPACE" 2>/dev/null || true
    kubectl ate delete access-policy -a "$ATESPACE" 2>/dev/null || true
    kubectl ate delete atespace "$ATESPACE" 2>/dev/null || true
  fi

  kubectl delete namespace "$ATESPACE" --ignore-not-found --wait=false 2>/dev/null || true

  if [[ "$FULL_CLUSTER" != "true" ]]; then
    echo "==> Removed ${ATESPACE} resources and kept existing cluster ${CLUSTER_NAME}."
    echo "    Re-run with '--full-cluster' if you also want to delete ate-system and the GKE cluster."
    exit 0
  fi

  kubectl delete namespace agent-secrets --ignore-not-found --wait=false 2>/dev/null || true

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
  if [[ "$FULL_CLUSTER" != "true" ]]; then
    echo "==> Cluster ${CLUSTER_NAME} not found; local cleanup complete."
    exit 0
  fi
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

rm -rf /tmp/substrate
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
