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
GE_PROJECT_NUMBER="${GE_PROJECT_NUMBER:-}"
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

if [ "${SA_CREATED}" = "true" ]; then
	echo "    Waiting 10s for IAM service account propagation..."
	sleep 10
fi

# Pass --condition=None explicitly so non-interactive (--quiet) runs succeed
# even on projects whose IAM policy already contains conditional bindings.
ATTEMPT=1
MAX_ATTEMPTS=6
until gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
	--member="serviceAccount:${PAYMENT_OPS_SA}" \
	--role="roles/run.developer" \
	--condition=None \
	--quiet >/dev/null 2>&1; do
	if [ "${ATTEMPT}" -ge "${MAX_ATTEMPTS}" ]; then
		gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
			--member="serviceAccount:${PAYMENT_OPS_SA}" \
			--role="roles/run.developer" \
			--condition=None \
			--quiet >/dev/null
		break
	fi
	echo "    Service account still propagating to IAM; retrying in 10s (${ATTEMPT}/${MAX_ATTEMPTS})..."
	sleep 10
	ATTEMPT=$((ATTEMPT + 1))
done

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
		--no-allow-unauthenticated \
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
		--no-allow-unauthenticated \
		--quiet
fi

gcloud run services update-traffic pay-gw-prod \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--to-revisions="pay-gw-prod-healthy=50,pay-gw-prod-canary-fail=50" \
	--quiet

gcloud run services add-iam-policy-binding pay-gw-prod \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--member="serviceAccount:${PAYMENT_OPS_SA}" \
	--role="roles/run.invoker" \
	--quiet >/dev/null

PAY_GW_URL=$(gcloud run services describe pay-gw-prod \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--format="value(status.url)")

# Note: payment-gateway-ops-mcp and sre-change-mgmt-mcp use --no-invoker-iam-check
# by default so Gemini Admin Console ("Refresh tools") and Agent Runtime can reach
# the /mcp endpoints when registered with Authentication = None (works even when
# Org Policy blocks allUsers). Internal target pay-gw-prod remains strictly
# IAM-authenticated (--no-allow-unauthenticated) using OIDC ID tokens from
# payment-ops-mcp-sa.
echo "5/6 Deploying Payment Gateway Ops MCP..."
gcloud run deploy payment-gateway-ops-mcp \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--source="${DEMO_DIR}/src/payment-gateway-ops-mcp" \
	--service-account="${PAYMENT_OPS_SA}" \
	--set-env-vars="GCP_PROJECT_ID=${PROJECT_ID},GCP_REGION=${REGION},TARGET_SERVICE_URL=${PAY_GW_URL},GOLDEN_REVISION=pay-gw-prod-healthy" \
	--no-invoker-iam-check \
	--quiet

echo "6/6 Deploying SRE Change Management & Freeze MCP..."
gcloud run deploy sre-change-mgmt-mcp \
	--project="${PROJECT_ID}" \
	--region="${REGION}" \
	--source="${DEMO_DIR}/src/sre-change-mgmt-mcp" \
	--no-invoker-iam-check \
	--quiet

if [ -n "${GE_PROJECT_NUMBER}" ]; then
	GE_SA="service-${GE_PROJECT_NUMBER}@gcp-sa-discoveryengine.iam.gserviceaccount.com"
	echo "Granting roles/run.invoker to ${GE_SA} on both MCP services (optional pre-binding for OIDC invoker enforcement)..."
	for svc in payment-gateway-ops-mcp sre-change-mgmt-mcp; do
		if ! gcloud run services add-iam-policy-binding "${svc}" \
			--project="${PROJECT_ID}" \
			--region="${REGION}" \
			--member="serviceAccount:${GE_SA}" \
			--role="roles/run.invoker" \
			--quiet >/dev/null; then
			echo "WARN: Could not bind ${GE_SA} on ${svc} (if blocked by iam.managed.allowedPolicyMembers, allowlist ${GE_SA} in Org Policy)." >&2
		fi
	done
fi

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
echo ""
echo "Note: pay-gw-prod requires Cloud Run IAM OIDC auth (only payment-ops-mcp-sa can invoke it)."
echo "The two MCP servers currently use --no-invoker-iam-check for Gemini Enterprise BYO MCP compatibility."
