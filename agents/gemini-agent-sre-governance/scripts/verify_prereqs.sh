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

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID}"
REGION="${REGION:-us-central1}"
TEMPLATE_LOCATION="${TEMPLATE_LOCATION:-${MODEL_ARMOR_LOCATION:-us}}"
TEMPLATE_ID="${TEMPLATE_ID:-${MODEL_ARMOR_TEMPLATE_ID:-ge-sre-demo-pii-guardrail}}"

if [ "${TEMPLATE_LOCATION}" = "global" ]; then
	MODELARMOR_ENDPOINT="https://modelarmor.googleapis.com/"
else
	MODELARMOR_ENDPOINT="https://modelarmor.${TEMPLATE_LOCATION}.rep.googleapis.com/"
fi

echo "Checking Cloud Run services in ${REGION}..."
for svc in pay-gw-prod payment-gateway-ops-mcp sre-change-mgmt-mcp; do
	URL=$(gcloud run services describe "${svc}" --project="${PROJECT_ID}" --region="${REGION}" --format="value(status.url)")
	echo "  OK  ${svc} -> ${URL}"
done

echo "Checking Model Armor template ${TEMPLATE_ID} in ${TEMPLATE_LOCATION}..."
if CLOUDSDK_API_ENDPOINT_OVERRIDES_MODELARMOR="${MODELARMOR_ENDPOINT}" \
	gcloud model-armor templates describe "${TEMPLATE_ID}" \
	--project="${PROJECT_ID}" \
	--location="${TEMPLATE_LOCATION}" \
	--format="value(name)"; then
	echo "  OK  Model Armor template found."
else
	echo "  WARN  Model Armor template ${TEMPLATE_ID} not found in ${TEMPLATE_LOCATION}."
	echo "        Create it in Cloud Console -> Security -> Model Armor before running Scene 2a."
fi
