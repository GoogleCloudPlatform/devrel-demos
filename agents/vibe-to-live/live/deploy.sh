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

# HARDENED (live/): Production-ready Cloud Run source deploy pattern.
#   1. Deploys from repo root (Procfile -> python3 live/app.py) while .gcloudignore excludes vibe/
#   2. --no-allow-unauthenticated enforces Cloud Run IAM / Identity-Aware Proxy (IAP)
#   3. Secrets mounted from Google Cloud Secret Manager (--set-secrets)
#   4. Dedicated least-privilege service account
#   5. --max-instances=1 keeps the demo SQLite state consistent (use Cloud SQL / Firestore to scale out)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}/.."

PROJECT_ID="${PROJECT_ID:-$(gcloud config get project --quiet 2>/dev/null || true)}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "Error: Set PROJECT_ID or configure an active gcloud project first." >&2
  exit 1
fi
REGION="${REGION:-us-east1}"

CLOUDSDK_CORE_INTERACTIVE_UX_STYLE=OFF gcloud alpha run deploy vibeconf-concierge-live \
  --project="${PROJECT_ID}" \
  --source . \
  --no-build \
  --base-image=python313 \
  --run-upload \
  --region="${REGION}" \
  --no-allow-unauthenticated \
  --service-account="vibeconf-concierge-sa@${PROJECT_ID}.iam.gserviceaccount.com" \
  --set-secrets="GEMINI_API_KEY=gemini-api-key:latest,SESSION_SIGNING_SECRET=session-signing-secret:latest" \
  --max-instances=1 \
  --concurrency=40 \
  --labels=managed-by=cloud-express \
  --quiet
