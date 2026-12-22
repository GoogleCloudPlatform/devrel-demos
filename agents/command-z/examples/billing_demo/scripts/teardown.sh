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
#
# Tear down optional Billing Demo resources to stop all ongoing Spanner and Cloud Run billing.
#
# Usage (from repository root):
#   CONFIRM_TEARDOWN=true PROJECT_ID=my-gcp-project GCS_BUCKET=my-demo-bucket ./examples/billing_demo/scripts/teardown.sh

set -euo pipefail

DEMO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT_DIR="$(cd "${DEMO_DIR}/../.." && pwd)"
cd "$ROOT_DIR"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

PROJECT_ID="${PROJECT_ID:-${COMMAND_Z_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}}"
REGION="${REGION:-${COMMAND_Z_LOCATION:-us-central1}}"
SPANNER_INSTANCE="${SPANNER_INSTANCE:-${COMMAND_Z_SPANNER_INSTANCE:-command-z-demo}}"
GCS_BUCKET="${GCS_BUCKET:-${COMMAND_Z_GCS_BUCKET:-}}"
TASKS_QUEUE="${TASKS_QUEUE:-${COMMAND_Z_TASKS_QUEUE:-command-z-outbox}}"
AR_REPO="${AR_REPO:-command-z}"

if [[ "${CONFIRM_TEARDOWN:-false}" != "true" ]]; then
  echo "Refusing to delete resources without CONFIRM_TEARDOWN=true." >&2
  echo "Example: CONFIRM_TEARDOWN=true PROJECT_ID=${PROJECT_ID:-<project>} GCS_BUCKET=${GCS_BUCKET:-<bucket>} ./examples/billing_demo/scripts/teardown.sh" >&2
  exit 1
fi
if [[ -z "$PROJECT_ID" ]]; then
  echo "ERROR: Set PROJECT_ID or COMMAND_Z_PROJECT_ID." >&2
  exit 1
fi

echo "==> Deleting Cloud Run services and smoke test job..."
for svc in command-z-console command-z-agent command-z-gateway; do
  gcloud run services delete "$svc" --region="$REGION" --project="$PROJECT_ID" --quiet >/dev/null 2>&1 || true
done
gcloud run jobs delete command-z-smoke-test --region="$REGION" --project="$PROJECT_ID" --quiet >/dev/null 2>&1 || true

echo "==> Deleting Cloud Tasks queue (${TASKS_QUEUE})..."
gcloud tasks queues delete "$TASKS_QUEUE" --location="$REGION" --project="$PROJECT_ID" --quiet >/dev/null 2>&1 || true

echo "==> Deleting Spanner instance (${SPANNER_INSTANCE})..."
gcloud spanner instances delete "$SPANNER_INSTANCE" --project="$PROJECT_ID" --quiet >/dev/null 2>&1 || true

if [[ -n "$GCS_BUCKET" ]]; then
  LABEL_VAL="$(gcloud storage buckets describe "gs://${GCS_BUCKET}" --project="$PROJECT_ID" --format='value(labels.command-z-demo)' 2>/dev/null || true)"
  if [[ "$LABEL_VAL" == "true" ]]; then
    echo "==> Deleting labeled demo bucket gs://${GCS_BUCKET}..."
    gcloud storage rm -r "gs://${GCS_BUCKET}" --quiet >/dev/null 2>&1 || true
  else
    echo "    Skipping gs://${GCS_BUCKET} (missing command-z-demo=true safety label)."
  fi
fi

echo "==> Deleting Artifact Registry repo (${AR_REPO})..."
gcloud artifacts repositories delete "$AR_REPO" --location="$REGION" --project="$PROJECT_ID" --quiet >/dev/null 2>&1 || true

echo "==> Teardown complete."
