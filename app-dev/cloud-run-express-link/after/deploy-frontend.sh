#!/usr/bin/env bash
set -euo pipefail

REGION="${GCP_REGION:-us-central1}"
PROJECT_ID=$(gcloud config get-value project)
FRONTEND_SA="vacation-frontend-sa@${PROJECT_ID}.iam.gserviceaccount.com"

# Deploy public frontend with global ambient networking enabled
gcloud beta run deploy vacation-frontend \
  --source ./frontend \
  --region "${REGION}" \
  --allow-unauthenticated \
  --service-account "${FRONTEND_SA}" \
  --ambient-networking \
  --ambient-scope=global \
  --remove-env-vars=BACKEND_URL \
  --quiet

FRONTEND_URL=$(gcloud run services describe vacation-frontend \
  --region "${REGION}" \
  --format 'value(status.url)')

echo "Frontend: ${FRONTEND_URL}"
