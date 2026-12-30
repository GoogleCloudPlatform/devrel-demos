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

# Builds and digest-pins the 4 Episode 4 container images (coder-agent:v3,
# test-runner:v1, pr-gate:v1, fleet-gateway:v1), deploys the starting gVisor
# WorkerPool, in-cluster OIDC pr-gate, and SPIFFE mTLS fleet-gateway (with
# built-in Live Coding Fleet Visualizer), grants OpenFGA editor permissions to
# fleet-gateway, and creates the baseline gvisor-smoke Actor for runtime contrast.

set -euo pipefail

LAB_DIR="${LAB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${LAB_DIR}/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

set -a && source "$ENV_FILE" && set +a
export PATH="${HOME}/.local/bin:${HOME}/go/bin:${PATH}"
ATESPACE="${ATESPACE:-coding-fleet}"
SUBSTRATE_VERSION="${SUBSTRATE_VERSION:-v1.1.0}"
CLUSTER_MACHINE_FAMILY="${CLUSTER_MACHINE_FAMILY:-${CLUSTER_MACHINE_TYPE%%-*}}"
CLUSTER_MACHINE_FAMILY="${CLUSTER_MACHINE_FAMILY:-c3}"
export CLUSTER_MACHINE_FAMILY SUBSTRATE_VERSION

set_env_var() {
  local key="$1"
  local val="$2"
  local tmp="${ENV_FILE}.tmp.$$"
  grep -v "^${key}=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$key" "$val" >> "$tmp"
  mv "$tmp" "$ENV_FILE"
}

build_and_pin() {
  local src_dir="$1"
  local img_name="$2"
  local tag="$3"
  local env_key="$4"

  local full_tag="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${img_name}:${tag}"
  echo "==> Building ${full_tag} via Cloud Build..."
  gcloud builds submit "$src_dir" \
    --project="$PROJECT_ID" \
    --region="$REGION" \
    --tag="$full_tag" \
    --quiet

  local digest
  digest="$(gcloud artifacts docker images describe "$full_tag" \
    --project="$PROJECT_ID" \
    --format='value(image_summary.digest)')"
  local pinned="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${img_name}@${digest}"
  set_env_var "$env_key" "$pinned"
  export "${env_key}=${pinned}"
  echo "==> Pinned ${env_key}=${pinned}"
}

echo "==> [1/6] Building and digest-pinning coder-agent:v3..."
build_and_pin "${LAB_DIR}/agent" "coder-agent" "v3" "AGENT_IMAGE_V3"

echo "==> [2/6] Building and digest-pinning test-runner:v1..."
build_and_pin "${LAB_DIR}/test-runner" "test-runner" "v1" "TEST_RUNNER_IMAGE"

echo "==> [3/6] Building and digest-pinning pr-gate:v1 and fleet-gateway:v1..."
build_and_pin "${LAB_DIR}/pr-gate" "pr-gate" "v1" "PR_GATE_IMAGE"
build_and_pin "${LAB_DIR}/gateway" "fleet-gateway" "v1" "GATEWAY_IMAGE"

echo "==> [4/6] Deploying starting gVisor WorkerPool (warm-gvisor-fleet)..."
envsubst '${SUBSTRATE_VERSION} ${CLUSTER_MACHINE_FAMILY}' \
  < "${LAB_DIR}/manifests/workerpool-gvisor.yaml.tmpl" | kubectl apply -f -
for _ in $(seq 1 30); do
  if kubectl get deployment warm-gvisor-fleet -n "${ATESPACE}" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
kubectl rollout status deployment/warm-gvisor-fleet -n "${ATESPACE}" --timeout=180s

echo "==> [5/6] Creating Atespace, OpenFGA editor binding, pr-gate, and fleet-gateway..."
kubectl ate get atespace "${ATESPACE}" >/dev/null 2>&1 || \
  kubectl ate create atespace "${ATESPACE}"

GW_PRINCIPAL="user:system:serviceaccount:${ATESPACE}:fleet-gateway"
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

envsubst '${PR_GATE_IMAGE} ${CLUSTER_MACHINE_FAMILY}' \
  < "${LAB_DIR}/manifests/pr-gate.yaml.tmpl" | kubectl apply -f -
kubectl rollout status deployment/pr-gate -n "${ATESPACE}" --timeout=120s

envsubst '${GATEWAY_IMAGE} ${CLUSTER_MACHINE_FAMILY}' \
  < "${LAB_DIR}/manifests/gateway.yaml.tmpl" | kubectl apply -f -
kubectl rollout status deployment/fleet-gateway -n "${ATESPACE}" --timeout=120s

echo "==> [6/6] Registering gVisor baseline template (triage-bot-v3-gvisor) and gvisor-smoke Actor..."
if ! kubectl ate get actor-template triage-bot-v3-gvisor -a "${ATESPACE}" >/dev/null 2>&1; then
  envsubst '${AGENT_IMAGE_V3}' \
    < "${LAB_DIR}/reference/actor-template-gvisor-smoke.yaml.tmpl" \
    | kubectl ate create actor-template -f -
fi

GOLDEN_TAG=""
for _ in $(seq 1 45); do
  GOLDEN_TAG="$(kubectl ate get actor-template triage-bot-v3-gvisor -a "${ATESPACE}" -o json \
    | python3 -c "import json, sys; d = json.load(sys.stdin) or {}; print((((d.get('status') or {}).get('goldenSnapshotStatus') or {}).get('goldenTag') or {}).get('name') or '')")"
  if [[ -n "$GOLDEN_TAG" ]]; then
    echo "==> gVisor Golden Snapshot ready: ${GOLDEN_TAG}"
    break
  fi
  sleep 4
done
if [[ -z "$GOLDEN_TAG" ]]; then
  echo "ERROR: Timed out waiting for triage-bot-v3-gvisor Golden Snapshot." >&2
  exit 1
fi

kubectl ate get actor gvisor-smoke -a "${ATESPACE}" >/dev/null 2>&1 || \
  kubectl ate create actor gvisor-smoke --template=triage-bot-v3-gvisor -a "${ATESPACE}" >/dev/null

echo "==> Base coding-fleet deployment complete (gVisor pool, pr-gate, fleet-gateway, and gvisor-smoke ready)."
