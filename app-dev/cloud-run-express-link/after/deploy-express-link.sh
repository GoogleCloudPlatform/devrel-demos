#!/usr/bin/env bash
set -euo pipefail

REGION="${GCP_REGION:-us-central1}"
PROJECT_ID=$(gcloud config get-value project)
BASE_URI="//run.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}"

# Create Express Link if it does not already exist
if ! gcloud beta network-services express-links describe vacation-link \
  --location=global >/dev/null 2>&1; then
  gcloud beta network-services express-links create vacation-link \
    --location=global \
    --source-services="${BASE_URI}/services/vacation-frontend" \
    --destination-services="${BASE_URI}/services/vacation-backend" \
    --matches-hostname=vacation-app-backend \
    --quiet
else
  echo "Express Link 'vacation-link' already exists."
fi
