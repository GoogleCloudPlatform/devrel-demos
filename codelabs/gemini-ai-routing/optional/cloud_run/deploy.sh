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
ENABLE_TRACE="${ENABLE_CLOUD_TRACE:-false}"

if [[ -z "${PROJECT_ID}" || -z "${GEMINI_API_KEY:-}" ]]; then
  echo "Set GOOGLE_CLOUD_PROJECT and GEMINI_API_KEY before running." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
BUILD_DIR="$(mktemp -d)"
trap 'rm -rf "${BUILD_DIR}"' EXIT

gcloud services enable \
  compute.googleapis.com \
  artifactregistry.googleapis.com \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  secretmanager.googleapis.com \
  logging.googleapis.com \
  monitoring.googleapis.com \
  cloudtrace.googleapis.com \
  --project="${PROJECT_ID}"

gcloud secrets describe gemini-api-key --project="${PROJECT_ID}" >/dev/null 2>&1 || \
  gcloud secrets create gemini-api-key --replication-policy="automatic" --project="${PROJECT_ID}"
printf "%s" "${GEMINI_API_KEY}" | gcloud secrets versions add gemini-api-key --data-file=- --project="${PROJECT_ID}" >/dev/null

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
gcloud secrets add-iam-policy-binding gemini-api-key \
  --project="${PROJECT_ID}" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor" >/dev/null

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/cloudtrace.agent" >/dev/null

create_metric() {
  local name="$1"
  local cfg="$2"
  if gcloud logging metrics describe "${name}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud logging metrics update "${name}" --project="${PROJECT_ID}" --config-from-file="${cfg}" >/dev/null
  else
    gcloud logging metrics create "${name}" --project="${PROJECT_ID}" --config-from-file="${cfg}" >/dev/null
  fi
}

cat > "${BUILD_DIR}/m_requests.yaml" <<'EOF'
description: "Total AI router requests by route and escalation status."
filter: 'resource.type="cloud_run_revision" AND jsonPayload.event="ai_routing_decision"'
metricDescriptor:
  metricKind: DELTA
  valueType: INT64
  unit: "1"
  labels:
    - key: route
      valueType: STRING
    - key: escalated_any
      valueType: BOOL
labelExtractors:
  route: 'EXTRACT(jsonPayload.route)'
  escalated_any: 'EXTRACT(jsonPayload.escalated_any)'
EOF
create_metric "ai_router_requests_total" "${BUILD_DIR}/m_requests.yaml"

cat > "${BUILD_DIR}/m_hop.yaml" <<'EOF'
description: "Decisions API hop latency in milliseconds."
filter: 'resource.type="cloud_run_revision" AND jsonPayload.event="ai_routing_decision" AND jsonPayload.router_latency_ms > 0'
valueExtractor: 'EXTRACT(jsonPayload.router_latency_ms)'
metricDescriptor:
  metricKind: DELTA
  valueType: DISTRIBUTION
  unit: "ms"
bucketOptions:
  exponentialBuckets:
    numFiniteBuckets: 32
    growthFactor: 1.4
    scale: 10.0
EOF
create_metric "ai_router_hop_latency_ms" "${BUILD_DIR}/m_hop.yaml"

cat > "${BUILD_DIR}/m_total.yaml" <<'EOF'
description: "End-to-end router latency in milliseconds."
filter: 'resource.type="cloud_run_revision" AND jsonPayload.event="ai_routing_decision"'
valueExtractor: 'EXTRACT(jsonPayload.total_latency_ms)'
metricDescriptor:
  metricKind: DELTA
  valueType: DISTRIBUTION
  unit: "ms"
bucketOptions:
  exponentialBuckets:
    numFiniteBuckets: 32
    growthFactor: 1.4
    scale: 10.0
EOF
create_metric "ai_router_total_latency_ms" "${BUILD_DIR}/m_total.yaml"

cat > "${BUILD_DIR}/m_conf.yaml" <<'EOF'
description: "Router confidence distribution by route."
filter: 'resource.type="cloud_run_revision" AND jsonPayload.event="ai_routing_decision"'
valueExtractor: 'EXTRACT(jsonPayload.confidence)'
metricDescriptor:
  metricKind: DELTA
  valueType: DISTRIBUTION
  unit: "1"
  labels:
    - key: route
      valueType: STRING
labelExtractors:
  route: 'EXTRACT(jsonPayload.route)'
bucketOptions:
  linearBuckets:
    numFiniteBuckets: 20
    width: 0.05
    offset: 0.0
EOF
create_metric "ai_router_confidence_dist" "${BUILD_DIR}/m_conf.yaml"

for dash in $(gcloud monitoring dashboards list --project="${PROJECT_ID}" \
  --filter='displayName="Gemini AI Router Dashboard"' --format='value(name)' 2>/dev/null || true); do
  gcloud monitoring dashboards delete "${dash}" --project="${PROJECT_ID}" --quiet >/dev/null || true
done

gcloud monitoring dashboards create \
  --project="${PROJECT_ID}" \
  --config-from-file="${SCRIPT_DIR}/dashboard.json" >/dev/null

for pol in $(gcloud monitoring policies list --project="${PROJECT_ID}" \
  --filter='displayName="Gemini AI Router — Escalation Storm Alert"' --format='value(name)' 2>/dev/null || true); do
  gcloud monitoring policies delete "${pol}" --project="${PROJECT_ID}" --quiet >/dev/null || true
done

gcloud monitoring policies create \
  --project="${PROJECT_ID}" \
  --policy-from-file="${SCRIPT_DIR}/alert_policy.json" >/dev/null || \
  echo "Note: alert policy creation deferred until log metrics propagate; re-run deploy.sh after sending test requests." >&2

cp "${REPO_ROOT}/router.py" "${REPO_ROOT}/agent.py" "${BUILD_DIR}/"
cp -r "${REPO_ROOT}/data" "${BUILD_DIR}/data"
cp "${SCRIPT_DIR}/server.py" "${SCRIPT_DIR}/requirements.txt" "${SCRIPT_DIR}/Dockerfile" "${BUILD_DIR}/"

gcloud run deploy gemini-ai-router \
  --source "${BUILD_DIR}" \
  --region "${REGION}" \
  --project "${PROJECT_ID}" \
  --set-secrets="GEMINI_API_KEY=gemini-api-key:latest" \
  --set-env-vars="ENABLE_CLOUD_TRACE=${ENABLE_TRACE}" \
  --memory=1Gi \
  --allow-unauthenticated
