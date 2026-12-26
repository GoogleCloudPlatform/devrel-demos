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

# Builds digest-pinned triage-bot:v2 and triage-gateway:v1, deploys the un-tuned
# pilot baseline WorkerPool (2 replicas x 1 slot/Worker = 2 slots) and in-cluster
# SPIFFE mTLS triage-gateway (IDLE_AFTER=30s, SUSPEND_MODE=sync), grants OpenFGA
# editor permission to triage-gateway, registers triage-bot-v2-pilot, and seeds
# 24 suspended engineer Actors (eng-01..eng-24).

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a
export PATH="${HOME}/.local/bin:${HOME}/go/bin:${PATH}"
ATESPACE="${ATESPACE:-triage-bench}"
SUBSTRATE_VERSION="${SUBSTRATE_VERSION:-v1.1.0}"
ACTOR_COUNT="${ACTOR_COUNT:-24}"
CLUSTER_MACHINE_FAMILY="${CLUSTER_MACHINE_FAMILY:-${CLUSTER_MACHINE_TYPE%%-*}}"
CLUSTER_MACHINE_FAMILY="${CLUSTER_MACHINE_FAMILY:-c3}"
export CLUSTER_MACHINE_FAMILY

set_env_var() {
  local key="$1"
  local val="$2"
  local tmp="${ENV_FILE}.tmp.$$"
  grep -v "^${key}=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$key" "$val" >> "$tmp"
  mv "$tmp" "$ENV_FILE"
}

echo "==> [1/6] Building and digest-pinning triage-bot:v2 via Cloud Build..."
V2_TAG="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/triage-bot:v2"
gcloud builds submit "${LAB_DIR}/agent" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --tag="$V2_TAG" \
  --quiet

V2_DIGEST="$(gcloud artifacts docker images describe "$V2_TAG" \
  --project="$PROJECT_ID" \
  --format='value(image_summary.digest)')"
AGENT_IMAGE_V2="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/triage-bot@${V2_DIGEST}"
set_env_var "AGENT_IMAGE_V2" "$AGENT_IMAGE_V2"
export AGENT_IMAGE_V2
echo "==> Pinned AGENT_IMAGE_V2=${AGENT_IMAGE_V2}"

echo "==> [2/6] Building and digest-pinning in-cluster mTLS triage-gateway..."
GW_TAG="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/triage-gateway:v1"
gcloud builds submit "${LAB_DIR}/gateway" \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --tag="$GW_TAG" \
  --quiet

GW_DIGEST="$(gcloud artifacts docker images describe "$GW_TAG" \
  --project="$PROJECT_ID" \
  --format='value(image_summary.digest)')"
GATEWAY_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/triage-gateway@${GW_DIGEST}"
set_env_var "GATEWAY_IMAGE" "$GATEWAY_IMAGE"
export GATEWAY_IMAGE
echo "==> Pinned GATEWAY_IMAGE=${GATEWAY_IMAGE}"

echo "==> [3/6] Deploying Zero-Secrets token refresher and namespace policy..."
envsubst '${PROJECT_ID}' < "${LAB_DIR}/manifests/token-refresher.yaml.tmpl" | kubectl apply -f -
kubectl rollout status deployment/gemini-token-refresher -n agent-secrets --timeout=120s
kubectl apply -f "${LAB_DIR}/manifests/namespace-policy.yaml"
kubectl rollout restart deployment/k8s-credential-provider -n ate-system
kubectl rollout status deployment/k8s-credential-provider -n ate-system --timeout=120s

echo "==> [4/6] Applying un-tuned pilot baseline WorkerPool (2 replicas x 1 slot/Worker, pinned to ${CLUSTER_MACHINE_FAMILY})..."
envsubst '${SUBSTRATE_VERSION} ${CLUSTER_MACHINE_FAMILY}' < "${LAB_DIR}/manifests/workerpool-pilot.yaml.tmpl" | kubectl apply -f -
for _ in $(seq 1 30); do
  if kubectl get deployment warm-gvisor-bench -n "${ATESPACE}" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
kubectl rollout status deployment/warm-gvisor-bench -n "${ATESPACE}" --timeout=180s

echo "==> [5/6] Creating Atespace, OpenFGA editor binding for triage-gateway, and baseline gateway..."
kubectl ate get atespace "${ATESPACE}" >/dev/null 2>&1 || \
  kubectl ate create atespace "${ATESPACE}"

GW_PRINCIPAL="user:system:serviceaccount:${ATESPACE}:triage-gateway"
EXISTING_POLICY="$(kubectl ate get access-policy -a "${ATESPACE}" -o json 2>/dev/null || true)"
if [[ -z "$EXISTING_POLICY" || "$EXISTING_POLICY" != *"bindings"* ]]; then
  kubectl ate create access-policy -a "${ATESPACE}" -f - <<EOF
bindings:
- role: editor
  members:
  - ${GW_PRINCIPAL}
EOF
elif ! grep -q "$GW_PRINCIPAL" <<<"$EXISTING_POLICY"; then
  UPDATED_POLICY="$(EXISTING_POLICY="$EXISTING_POLICY" python3 - "$GW_PRINCIPAL" <<'PYEOF'
import json, os, sys
doc = json.loads(os.environ["EXISTING_POLICY"])
bindings = doc.setdefault("bindings", [])
principal = sys.argv[1]
for b in bindings:
  if b.get("role") == "editor":
    members = b.setdefault("members", [])
    if principal not in members:
      members.append(principal)
    break
else:
  bindings.append({"role": "editor", "members": [principal]})
print(json.dumps(doc))
PYEOF
)"
  kubectl ate update access-policy -a "${ATESPACE}" -f - <<<"$UPDATED_POLICY"
fi

envsubst '${GATEWAY_IMAGE} ${CLUSTER_MACHINE_FAMILY}' < "${LAB_DIR}/manifests/gateway.yaml.tmpl" | kubectl apply -f -
kubectl rollout status deployment/triage-gateway -n "${ATESPACE}" --timeout=120s

echo "==> [6/6] Registering triage-bot-v2-pilot (Golden Snapshot) and provisioning ${ACTOR_COUNT} suspended Actors..."
if ! kubectl ate get actor-template triage-bot-v2-pilot -a "${ATESPACE}" >/dev/null 2>&1; then
  envsubst '${PROJECT_ID} ${AGENT_IMAGE_V2}' \
    < "${LAB_DIR}/manifests/actor-template-pilot.yaml.tmpl" \
    | kubectl ate create actor-template -f -
fi

GOLDEN_TAG=""
for _ in $(seq 1 45); do
  GOLDEN_TAG="$(kubectl ate get actor-template triage-bot-v2-pilot -a "${ATESPACE}" -o json \
    | jq -r '.status.goldenSnapshotStatus.goldenTag.name // empty')"
  if [[ -n "$GOLDEN_TAG" ]]; then
    echo "==> Golden Snapshot ready: ${GOLDEN_TAG}"
    break
  fi
  sleep 4
done
if [[ -z "$GOLDEN_TAG" ]]; then
  echo "ERROR: Timed out waiting for triage-bot-v2-pilot Golden Snapshot." >&2
  exit 1
fi

for i in $(seq -w 1 "$ACTOR_COUNT"); do
  ACTOR_NAME="eng-${i}"
  kubectl ate get actor "$ACTOR_NAME" -a "${ATESPACE}" >/dev/null 2>&1 || \
    kubectl ate create actor "$ACTOR_NAME" --template=triage-bot-v2-pilot -a "${ATESPACE}" >/dev/null
done

# Attach Zero-Secrets Gemini EgressPolicy to eng-01 for live Gemini smoke verification.
if ! kubectl ate get egress-policy eng-01 -a "${ATESPACE}" -o json 2>/dev/null \
  | jq -e '.rules | length > 0' >/dev/null 2>&1; then
  kubectl ate create egress-policy eng-01 -a "${ATESPACE}" \
    -f "${LAB_DIR}/manifests/egress-policy.yaml"
fi

echo "==> Pilot baseline deployed: ${ACTOR_COUNT} Actors (eng-01..eng-${ACTOR_COUNT}) ready in ${ATESPACE}."
