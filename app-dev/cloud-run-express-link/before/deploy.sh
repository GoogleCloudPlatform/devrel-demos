#!/usr/bin/env bash
set -euo pipefail

REGION="${GCP_REGION:-us-central1}"
PROJECT_ID=$(gcloud config get-value project)
FRONTEND_SA="vacation-frontend-sa@${PROJECT_ID}.iam.gserviceaccount.com"

# 1. Ensure frontend service account exists
gcloud iam service-accounts create vacation-frontend-sa \
  --display-name="Vacation Frontend" \
  --quiet 2>/dev/null || true

# 2. Deploy private backend
gcloud run deploy vacation-backend \
  --source ./backend \
  --region "${REGION}" \
  --no-allow-unauthenticated \
  --quiet

BACKEND_URL=$(gcloud run services describe vacation-backend \
  --region "${REGION}" \
  --format 'value(status.url)')

# 3. Allow frontend to invoke private backend
gcloud run services add-iam-policy-binding vacation-backend \
  --region "${REGION}" \
  --member "serviceAccount:${FRONTEND_SA}" \
  --role "roles/run.invoker" \
  --quiet

# 4. Deploy public frontend
gcloud beta run deploy vacation-frontend \
  --source ./frontend \
  --region "${REGION}" \
  --allow-unauthenticated \
  --service-account "${FRONTEND_SA}" \
  --set-env-vars "BACKEND_URL=${BACKEND_URL}" \
  --no-ambient-networking \
  --quiet

FRONTEND_URL=$(gcloud run services describe vacation-frontend \
  --region "${REGION}" \
  --format 'value(status.url)')

echo "Frontend: ${FRONTEND_URL}"
echo "Backend : ${BACKEND_URL}"
