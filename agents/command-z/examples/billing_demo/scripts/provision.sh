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
# Provision dedicated Google Cloud resources for the optional Billing Demo:
#   1. Dedicated Spanner instance (100 processing units) + billing_ops DB + schema.sql
#   2. Dedicated Cloud Storage bucket labeled command-z-demo=true with Object Versioning + 7-day Soft Delete
#   3. Dedicated Cloud Tasks queue (command-z-outbox)
#
# Cost note: A 100-PU Spanner instance bills continuously while active. Run
# ./examples/billing_demo/scripts/teardown.sh when you are finished testing.
#
# Usage (from repository root):
#   PROJECT_ID=my-gcp-project GCS_BUCKET=my-unique-command-z-bucket ./examples/billing_demo/scripts/provision.sh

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
SPANNER_CONFIG="${SPANNER_CONFIG:-regional-${REGION}}"
SPANNER_INSTANCE="${SPANNER_INSTANCE:-${COMMAND_Z_SPANNER_INSTANCE:-command-z-demo}}"
SPANNER_DATABASE="${SPANNER_DATABASE:-${COMMAND_Z_SPANNER_DATABASE:-billing_ops}}"
SPANNER_PROCESSING_UNITS="${SPANNER_PROCESSING_UNITS:-100}"
GCS_BUCKET="${GCS_BUCKET:-${COMMAND_Z_GCS_BUCKET:-}}"
TASKS_QUEUE="${TASKS_QUEUE:-${COMMAND_Z_TASKS_QUEUE:-command-z-outbox}}"

if [[ -z "$PROJECT_ID" ]]; then
  echo "ERROR: Set PROJECT_ID or COMMAND_Z_PROJECT_ID." >&2
  exit 1
fi
if [[ -z "$GCS_BUCKET" ]]; then
  echo "ERROR: Set a globally unique dedicated GCS_BUCKET (do not reuse a production bucket)." >&2
  exit 1
fi

echo "==> Provisioning dedicated Command-Z Billing Demo resources in project=${PROJECT_ID} region=${REGION}"
echo "    Note: Spanner (${SPANNER_PROCESSING_UNITS} PU) bills hourly until removed via teardown.sh."

gcloud services enable \
  spanner.googleapis.com \
  storage.googleapis.com \
  cloudtasks.googleapis.com \
  --project="$PROJECT_ID" --quiet

echo "==> Ensuring dedicated Cloud Storage bucket gs://${GCS_BUCKET} (versioned + 7-day soft delete + demo label)..."
if ! gcloud storage buckets describe "gs://${GCS_BUCKET}" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${GCS_BUCKET}" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --uniform-bucket-level-access \
    --soft-delete-duration=7d \
    --quiet
fi
gcloud storage buckets update "gs://${GCS_BUCKET}" \
  --project="$PROJECT_ID" \
  --versioning \
  --soft-delete-duration=7d \
  --update-labels="command-z-demo=true" \
  --quiet

echo "==> Ensuring Spanner instance (${SPANNER_INSTANCE}, ${SPANNER_PROCESSING_UNITS} PU)..."
if ! gcloud spanner instances describe "$SPANNER_INSTANCE" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud spanner instances create "$SPANNER_INSTANCE" \
    --project="$PROJECT_ID" \
    --config="$SPANNER_CONFIG" \
    --description="Command-Z Billing Demo Instance" \
    --processing-units="$SPANNER_PROCESSING_UNITS" \
    --quiet
fi

echo "==> Ensuring Spanner database (${SPANNER_DATABASE}) and applying examples/billing_demo/schema.sql..."
if ! gcloud spanner databases describe "$SPANNER_DATABASE" \
  --instance="$SPANNER_INSTANCE" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud spanner databases create "$SPANNER_DATABASE" \
    --instance="$SPANNER_INSTANCE" \
    --project="$PROJECT_ID" \
    --ddl-file="examples/billing_demo/schema.sql" \
    --quiet
else
  echo "    Database ${SPANNER_DATABASE} already exists (skipping initial DDL)."
fi

echo "==> Ensuring Cloud Tasks queue (${TASKS_QUEUE})..."
if ! gcloud tasks queues describe "$TASKS_QUEUE" \
  --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud tasks queues create "$TASKS_QUEUE" \
    --location="$REGION" \
    --project="$PROJECT_ID" \
    --quiet
fi

echo ""
echo "================================================================="
echo "Command-Z Billing Demo resources ready:"
echo "  Spanner : ${SPANNER_INSTANCE}/${SPANNER_DATABASE}"
echo "  Bucket  : gs://${GCS_BUCKET} (label command-z-demo=true, versioning + 7d soft delete)"
echo "  Queue   : ${REGION}/${TASKS_QUEUE}"
echo ""
echo "Next: ./examples/billing_demo/scripts/deploy.sh or python3 examples/billing_demo/server.py"
echo "When done: CONFIRM_TEARDOWN=true ./examples/billing_demo/scripts/teardown.sh"
echo "================================================================="
