#!/usr/bin/env bash
set -euo pipefail

REGION="${GCP_REGION:-us-central1}"
PROJECT_ID=$(gcloud config get-value project)
FRONTEND_SA="vacation-frontend-sa@${PROJECT_ID}.iam.gserviceaccount.com"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 1. Ensure frontend service account exists
gcloud iam service-accounts create vacation-frontend-sa \
  --display-name="Vacation Frontend" \
  --quiet 2>/dev/null || true

# 2. Deploy private backend
gcloud run deploy vacation-backend \
  --source "${SCRIPT_DIR}/backend" \
  --region "${REGION}" \
  --no-allow-unauthenticated \
  --quiet

# 3. Allow frontend to invoke private backend
gcloud run services add-iam-policy-binding vacation-backend \
  --region "${REGION}" \
  --member "serviceAccount:${FRONTEND_SA}" \
  --role "roles/run.invoker" \
  --quiet

# 4. Enable Traffic Director API and grant sidecar client role
"${SCRIPT_DIR}/setup-traffic-director.sh"

# 5. Deploy public frontend with global ambient networking
"${SCRIPT_DIR}/deploy-frontend.sh"

# 6. Create Express Link from frontend to backend
"${SCRIPT_DIR}/deploy-express-link.sh"
