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
APP_ID="${APP_ID:?Set APP_ID (Gemini Enterprise App/Engine ID)}"
LOCATION="${LOCATION:-global}"
TEMPLATE_LOCATION="${TEMPLATE_LOCATION:-${MODEL_ARMOR_LOCATION:-us}}"
TEMPLATE_ID="${TEMPLATE_ID:-${MODEL_ARMOR_TEMPLATE_ID:-ge-sre-demo-pii-guardrail}}"
FAILURE_MODE="${FAILURE_MODE:-FAIL_CLOSED}"

if [ "${LOCATION}" = "global" ]; then
	API_HOST="discoveryengine.googleapis.com"
else
	API_HOST="${LOCATION}-discoveryengine.googleapis.com"
fi

TEMPLATE_NAME="projects/${PROJECT_ID}/locations/${TEMPLATE_LOCATION}/templates/${TEMPLATE_ID}"
ASSISTANT_URL="https://${API_HOST}/v1/projects/${PROJECT_ID}/locations/${LOCATION}/collections/default_collection/engines/${APP_ID}/assistants/default_assistant?updateMask=customerPolicy.modelArmorConfig"

echo "Binding Model Armor template ${TEMPLATE_NAME} to Gemini Enterprise app ${APP_ID} (${LOCATION})..."
TOKEN=$(gcloud auth print-access-token)
curl -fsS -X PATCH \
	-H "Authorization: Bearer ${TOKEN}" \
	-H "Content-Type: application/json" \
	-H "X-Goog-User-Project: ${PROJECT_ID}" \
	"${ASSISTANT_URL}" \
	-d "{
		\"customerPolicy\": {
			\"modelArmorConfig\": {
				\"userPromptTemplate\": \"${TEMPLATE_NAME}\",
				\"responseTemplate\": \"${TEMPLATE_NAME}\",
				\"failureMode\": \"${FAILURE_MODE}\"
			}
		}
	}"
echo ""
echo "Model Armor binding updated."
