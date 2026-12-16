#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

set -euo pipefail

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"

gcloud run services delete gemini-ai-router --region="${REGION}" --project="${PROJECT_ID}" --quiet 2>/dev/null || true

for dash in $(gcloud monitoring dashboards list --project="${PROJECT_ID}" \
  --filter='displayName="Gemini AI Router Dashboard"' --format='value(name)' 2>/dev/null || true); do
  gcloud monitoring dashboards delete "${dash}" --project="${PROJECT_ID}" --quiet || true
done

for pol in $(gcloud monitoring policies list --project="${PROJECT_ID}" \
  --filter='displayName="Gemini AI Router — Escalation Storm Alert"' --format='value(name)' 2>/dev/null || true); do
  gcloud monitoring policies delete "${pol}" --project="${PROJECT_ID}" --quiet || true
done

for m in ai_router_requests_total ai_router_hop_latency_ms ai_router_total_latency_ms ai_router_confidence_dist; do
  gcloud logging metrics delete "${m}" --project="${PROJECT_ID}" --quiet 2>/dev/null || true
done

gcloud secrets delete gemini-api-key --project="${PROJECT_ID}" --quiet 2>/dev/null || true
gcloud artifacts packages delete gemini-ai-router \
  --repository="cloud-run-source-deploy" \
  --location="${REGION}" \
  --project="${PROJECT_ID}" \
  --quiet 2>/dev/null || true
bq rm -r -f -d "${PROJECT_ID}:ai_routing_lab" 2>/dev/null || true
