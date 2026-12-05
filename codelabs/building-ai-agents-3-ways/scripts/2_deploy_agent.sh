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

# Step 2 (Way 1): Pre-provision Agent Identity, grant least-privilege IAM roles first,
# then deploy the ADK Refund Agent from source with `adk deploy agent_engine`.
# Idempotent: re-running updates the same Agent Runtime instance in place.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ ! -f "${HOME}/cymbal_env.sh" ]]; then
  echo "ERROR: Run ./scripts/bootstrap.sh first."
  exit 1
fi
# shellcheck source=/dev/null
source "${HOME}/cymbal_env.sh"

if [[ -z "${MCP_SERVER_NAME:-}" ]]; then
  echo "ERROR: MCP_SERVER_NAME not found. Run ./scripts/1_deploy_tool.sh first."
  exit 1
fi

echo "============================================================"
echo " Way 1 (Part B): Deploy ADK Refund Agent + Agent Identity"
echo "============================================================"

export UV_PROJECT_ENVIRONMENT="${HOME}/.venvs/cymbal-refund-agent"
rm -rf "${REPO_ROOT}/refund_agent/.venv" "${REPO_ROOT}/refund_agent/__pycache__"

echo "[1/4] Installing local CLI dependencies..."
(cd "${REPO_ROOT}" && uv sync --quiet)

echo "[2/4] Provisioning Agent Runtime & Agent Identity..."
(cd "${REPO_ROOT}" && uv run python scripts/runtime.py \
  --project="${PROJECT_ID}" \
  --region="${REGION}")

# Reload REFUND_AGENT_ENGINE_ID, REFUND_AGENT_RESOURCE_NAME, REFUND_AGENT_PRINCIPAL
# shellcheck source=/dev/null
source "${HOME}/cymbal_env.sh"

echo "[3/4] Granting least-privilege IAM roles BEFORE container startup..."
gcloud run services add-iam-policy-binding cymbal-orders-mcp \
  --region="${REGION}" \
  --project="${PROJECT_ID}" \
  --member="${REFUND_AGENT_PRINCIPAL}" \
  --role="roles/run.invoker" \
  --quiet >/dev/null

for ROLE in \
  "roles/agentregistry.viewer" \
  "roles/modelarmor.user" \
  "roles/browser" \
  "roles/logging.logWriter" \
  "roles/cloudtrace.agent" \
  "roles/monitoring.metricWriter" \
  "roles/telemetry.writer" \
  "roles/serviceusage.serviceUsageConsumer"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="${REFUND_AGENT_PRINCIPAL}" \
    --role="${ROLE}" \
    --condition=None \
    --quiet >/dev/null
done

echo "[4/4] Deploying refund_agent with adk deploy agent_engine (takes ~3-5 minutes)..."
ENV_FILE="${REPO_ROOT}/refund_agent/.env"
trap 'rm -f "${ENV_FILE}"' EXIT

cat <<EOF > "${ENV_FILE}"
PROJECT_ID=${PROJECT_ID}
GOOGLE_GENAI_USE_VERTEXAI=true
REGION=${REGION}
MCP_SERVER_NAME=${MCP_SERVER_NAME}
MODEL_ARMOR_TEMPLATE_ID=${MODEL_ARMOR_TEMPLATE_ID:-cymbal-shop-guardrails}
GEMINI_MODEL=gemini-3.5-flash
OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=EVENT_ONLY
EOF

(cd "${REPO_ROOT}" && uv run adk deploy agent_engine \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --display_name="cymbal-refund-agent" \
  --description="Custom ADK support agent connected to Cymbal Shop's private Orders MCP server, secured with Agent Identity and Model Armor." \
  --agent_engine_id="${REFUND_AGENT_ENGINE_ID}" \
  --otel_to_cloud \
  refund_agent)

echo ""
echo "============================================================"
echo " Cymbal Refund Agent is Live & Secured!"
echo "  [OK] Hosted on Agent Runtime  : ${REFUND_AGENT_ENGINE_ID}"
echo "  [OK] Resource Path (Way 3)    : ${REFUND_AGENT_RESOURCE_NAME}"
echo "  [OK] Unique Agent Identity    : ${REFUND_AGENT_PRINCIPAL}"
echo "  [OK] Least-privilege access   : ONLY cymbal-orders-mcp + Model Armor"
echo "  [OK] Auto-registered in       : Agent Registry"
echo ""
echo " Next step: Run ./scripts/3_test_agent.sh"
echo "============================================================"

