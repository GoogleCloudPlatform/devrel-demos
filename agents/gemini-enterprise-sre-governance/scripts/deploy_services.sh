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

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-us-central1}"
PAYMENT_OPS_SA_NAME="payment-ops-mcp-sa"
PAYMENT_OPS_SA="${PAYMENT_OPS_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

echo "1/6 Enabling required Cloud Run, Build, Artifact Registry, and IAM APIs..."
gcloud services enable \
	run.googleapis.com \
	cloudbuild.googleapis.com \
	artifactregistry.googleapis.com \
	iam.googleapis.com \
	--project="${PROJECT_ID}" \
	--quiet

echo "2/6 Ensuring service account ${PAYMENT_OPS_SA} exists with roles/run.developer..."
SA_CREATED=false
if ! gcloud iam service-accounts describe "${PAYMENT_OPS_SA}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
	gcloud iam service-accounts create "${PAYMENT_OPS_SA_NAME}" \
		--project="${PROJECT_ID}" \
		--display-name="Payment Gateway Ops MCP Service Account" \
		--quiet
	SA_CREATED=true
fi

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
	--member="serviceAccount:${PAYMENT_OPS_SA}" \
	--role="roles/run.developer" \
	--quiet >/dev/null

if [ "${SA_CREATED}" = "true" ]; then
	echo "    Waiting 15s for IAM service account propagation..."
	sleep 15
fi

echo "3/6 Deploying golden healthy revision of pay-gw-prod..."
if gcloud run revisions describe pay-gw-prod-healthy \
	--project="${PROJECT_ID}" \
	--region="${REGION}" >/dev/null 2>&1; then
	echo "    Revision pay-gw-prod-healthy already exists; skipping re-creation."
else
	gcloud run deploy pay-gw-prod \
		--project="${PROJECT_ID}" \
		--region="${REGION}" \
		--source="${DEMO_DIR}/src/pay-gw-prod" \
		--revision-suffix="healthy" \
		--set-env-vars="SIMULATE_FAILURE=false" \
		--allow-unauthenticated \
		--quiet
fi

echo "4/6 Deploying failing canary revision of pay-gw-prod (50/50 split)..."
if gcloud run revisions describe pay-gw-prod-canary-fail \
	--project="${PROJECT_ID}" \
	--region="${REGION}" >/dev/null 2>&1; then
	echo "    Revision pay-gw-prod-canary-fail already exists; skipping re-creation."
else
	IMAGE_URL=$(gcloud run revisions describe pay-gw-prod-healthy \
		--project="${PROJECT_ID}" \
		--region="${REGION}" \
		--format="value(spec.containers[0].image)")
	gcloud run deploy pay-gw-prod \
		--project="${PROJECT_ID}" \
		--region="${REGION}" \
		--image="${IMAGE_URL}" \
		--revision-suffix="canary-fail" \
		--set-env-vars="SIMULATE_FAILURE=true" \
		--no-traffic \
		--allow-unauthenticated \
		--quiet
fi

gcloud run services update-traffic pay-gw-prod \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--to-revisions="pay-gw-prod-healthy=50,pay-gw-prod-canary-fail=50" \
	--quiet

PAY_GW_URL=$(gcloud run services describe pay-gw-prod \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--format="value(status.url)")

echo "5/6 Deploying Payment Gateway Ops MCP..."
gcloud run deploy payment-gateway-ops-mcp \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--source="${DEMO_DIR}/src/payment-gateway-ops-mcp" \
	--service-account="${PAYMENT_OPS_SA}" \
	--set-env-vars="GCP_PROJECT_ID=${PROJECT_ID},GCP_REGION=${REGION},TARGET_SERVICE_URL=${PAY_GW_URL},GOLDEN_REVISION=pay-gw-prod-healthy" \
	--allow-unauthenticated \
	--quiet

echo "6/6 Deploying SRE Change Management & Freeze MCP..."
gcloud run deploy sre-change-mgmt-mcp \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--source="${DEMO_DIR}/src/sre-change-mgmt-mcp" \
	--allow-unauthenticated \
	--quiet

OPS_URL=$(gcloud run services describe payment-gateway-ops-mcp \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--format="value(status.url)")
SRE_URL=$(gcloud run services describe sre-change-mgmt-mcp \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--format="value(status.url)")

echo ""
echo "=== Copy these MCP Server URLs into Gemini Admin Console (+ Add MCP Server) ==="
echo "Payment Gateway Ops MCP:        ${OPS_URL}/mcp"
echo "SRE Change Management MCP:      ${SRE_URL}/mcp"
