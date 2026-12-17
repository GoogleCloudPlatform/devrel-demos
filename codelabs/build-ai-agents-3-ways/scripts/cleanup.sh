#!/usr/bin/env bash
# Cymbal Shop Workshop Cleanup Script (Build AI Agents 3 Ways)
# Deletes the BigQuery dataset, policy Cloud Storage bucket, and local helper files.

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
BQ_DATASET="${BQ_DATASET:-cymbal_shop}"
POLICY_BUCKET="${POLICY_BUCKET:-${PROJECT_ID}-cymbal-policies}"

if [[ -n "${PROJECT_ID}" && "${PROJECT_ID}" != "(unset)" ]]; then
  echo "Deleting BigQuery dataset ${PROJECT_ID}:${BQ_DATASET}..."
  bq rm -r -f -d "${PROJECT_ID}:${BQ_DATASET}" 2>/dev/null || true

  echo "Deleting Cloud Storage bucket gs://${POLICY_BUCKET}..."
  gcloud storage rm --recursive "gs://${POLICY_BUCKET}" --quiet 2>/dev/null || true
fi

echo "Removing local helper files..."
rm -f "${HOME}/cymbal_env.sh" "${HOME}/verified_query.sql"

echo "Cleanup complete! Delete console-created agents (BigQuery Agents Hub, Gemini Apps, and optional agent runtime deployment) or shut down your workshop project."
