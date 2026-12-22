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

# Builds triage-bot v1 (digest-pinned), deploys the external Gemini token
# refresher + 1-replica WorkerPool + triage-lab Atespace + triage-bot-v1
# ActorTemplate (waits for Golden Snapshot), and creates actor `dev-alice`.

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a
export PATH="${HOME}/.local/bin:${HOME}/go/bin:${PATH}"
ATESPACE="${ATESPACE:-triage-lab}"

set_env_var() {
  local key="$1"
  local val="$2"
  local tmp="${ENV_FILE}.tmp.$$"
  grep -v "^${key}=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$key" "$val" >> "$tmp"
  mv "$tmp" "$ENV_FILE"
}

echo "==> [1/5] Building triage-bot:v1 with Cloud Build..."
V1_TAG="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/triage-bot:v1"
gcloud builds submit "${LAB_DIR}/agent" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --tag="$V1_TAG" \
  --quiet

V1_DIGEST="$(gcloud artifacts docker images describe "$V1_TAG" \
  --project="$PROJECT_ID" \
  --format='value(image_summary.digest)')"
AGENT_IMAGE_V1="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/triage-bot@${V1_DIGEST}"
set_env_var "AGENT_IMAGE_V1" "$AGENT_IMAGE_V1"
export AGENT_IMAGE_V1
echo "==> Pinned AGENT_IMAGE_V1=${AGENT_IMAGE_V1}"

echo "==> [2/5] Deploying Zero-Secrets token refresher and namespace policy..."
envsubst '${PROJECT_ID}' < "${LAB_DIR}/manifests/token-refresher.yaml.tmpl" | kubectl apply -f -
kubectl rollout status deployment/gemini-token-refresher -n agent-secrets --timeout=120s
kubectl apply -f "${LAB_DIR}/manifests/namespace-policy.yaml"
kubectl rollout restart deployment/k8s-credential-provider -n ate-system
kubectl rollout status deployment/k8s-credential-provider -n ate-system --timeout=120s

echo "==> [3/5] Applying 1-replica gVisor WorkerPool in namespace ${ATESPACE}..."
envsubst '${SUBSTRATE_VERSION}' < "${LAB_DIR}/manifests/workerpool.yaml.tmpl" | kubectl apply -f -
kubectl wait --for=condition=Ready pod -l ate.dev/worker-pool=warm-gvisor-triage \
  -n "${ATESPACE}" --timeout=180s

echo "==> [4/5] Creating Atespace ${ATESPACE} and ActorTemplate triage-bot-v1..."
kubectl ate get atespace "${ATESPACE}" >/dev/null 2>&1 || \
  kubectl ate create atespace "${ATESPACE}"

if ! kubectl ate get actor-template triage-bot-v1 -a "${ATESPACE}" >/dev/null 2>&1; then
  envsubst '${PROJECT_ID} ${AGENT_IMAGE_V1}' \
    < "${LAB_DIR}/manifests/actor-template-v1.yaml.tmpl" \
    | kubectl ate create actor-template -f -
fi

echo "==> Waiting for triage-bot-v1 Golden Snapshot..."
for _ in $(seq 1 45); do
  GOLDEN_TAG="$(kubectl ate get actor-template triage-bot-v1 -a "${ATESPACE}" -o json \
    | jq -r '.status.goldenSnapshotStatus.goldenTag.name // empty')"
  if [[ -n "$GOLDEN_TAG" ]]; then
    echo "==> Golden Snapshot ready: ${GOLDEN_TAG}"
    break
  fi
  sleep 4
done
if [[ -z "${GOLDEN_TAG:-}" ]]; then
  echo "ERROR: Timed out waiting for triage-bot-v1 Golden Snapshot." >&2
  kubectl ate get actor-template triage-bot-v1 -a "${ATESPACE}" -o yaml >&2
  exit 1
fi

echo "==> [5/5] Creating actor dev-alice and attaching Zero-Secrets EgressPolicy..."
kubectl ate get actor dev-alice -a "${ATESPACE}" >/dev/null 2>&1 || \
  kubectl ate create actor dev-alice --template=triage-bot-v1 -a "${ATESPACE}"

if ! kubectl ate get egress-policy dev-alice -a "${ATESPACE}" -o json 2>/dev/null \
  | jq -e '.rules | length > 0' >/dev/null 2>&1; then
  kubectl ate create egress-policy dev-alice -a "${ATESPACE}" \
    -f "${LAB_DIR}/manifests/egress-policy.yaml"
fi

echo "==> triage-bot-v1 deployment complete."
