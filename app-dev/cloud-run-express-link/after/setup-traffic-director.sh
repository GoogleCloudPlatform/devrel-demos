#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID=$(gcloud config get-value project)
FRONTEND_SA="vacation-frontend-sa@${PROJECT_ID}.iam.gserviceaccount.com"

# 1. Enable Traffic Director API for ambient networking
gcloud services enable trafficdirector.googleapis.com --quiet

# 2. Grant Traffic Director client role to the frontend service account
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${FRONTEND_SA}" \
  --role="roles/trafficdirector.client" \
  --quiet
