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

# Cymbal Shop Workshop Cleanup Script

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -f "${HOME}/cymbal_env.sh" ]]; then
  # shellcheck source=/dev/null
  source "${HOME}/cymbal_env.sh"
fi

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
MODEL_ARMOR_TEMPLATE_ID="${MODEL_ARMOR_TEMPLATE_ID:-cymbal-shop-guardrails}"
POLICY_BUCKET="${POLICY_BUCKET:-${PROJECT_ID}-cymbal-policies}"

echo "Cleaning up Cymbal Shop workshop resources in project: ${PROJECT_ID}..."

if [[ -n "${REFUND_AGENT_ENGINE_ID:-}" ]]; then
  echo "[1/6] Deleting Agent Runtime instance (${REFUND_AGENT_ENGINE_ID})..."
  export UV_PROJECT_ENVIRONMENT="${HOME}/.venvs/cymbal-refund-agent"
  (cd "${REPO_ROOT}" && uv run python scripts/runtime.py \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --agent-engine-id="${REFUND_AGENT_ENGINE_ID}" \
    --delete) || true
fi

echo "[2/6] Deleting Agent Registry service & Cloud Run MCP server..."
gcloud agent-registry services delete cymbal-orders-mcp \
  --project="${PROJECT_ID}" --location="${REGION}" --quiet 2>/dev/null || true
gcloud run services delete cymbal-orders-mcp \
  --project="${PROJECT_ID}" --region="${REGION}" --quiet 2>/dev/null || true

echo "[3/6] Deleting Model Armor template..."
gcloud config set api_endpoint_overrides/modelarmor "https://modelarmor.${REGION}.rep.googleapis.com/" >/dev/null 2>&1 || true
gcloud model-armor templates delete "${MODEL_ARMOR_TEMPLATE_ID}" \
  --project="${PROJECT_ID}" --location="${REGION}" --quiet 2>/dev/null || true
gcloud config unset api_endpoint_overrides/modelarmor >/dev/null 2>&1 || true

echo "[4/6] Deleting BigQuery datasets..."
bq rm -r -f -d "${PROJECT_ID}:shop_curated" 2>/dev/null || true
bq rm -r -f -d "${PROJECT_ID}:shop_raw" 2>/dev/null || true
bq rm -r -f -d "${PROJECT_ID}:shop_audit" 2>/dev/null || true

echo "[5/6] Deleting Cloud Storage bucket..."
gcloud storage rm -r "gs://${POLICY_BUCKET}" 2>/dev/null || true

echo "[6/6] Removing local environment file..."
rm -f "${HOME}/cymbal_env.sh"

echo ""
echo "Automated cleanup complete!"
echo "Remember to delete your BigQuery Data Agent and Gemini Enterprise app in the Cloud Console,"
echo "or shut down your dedicated workshop project."
