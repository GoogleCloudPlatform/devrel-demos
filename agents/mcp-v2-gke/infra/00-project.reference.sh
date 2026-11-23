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

# Reference only: the project steps as commands. It always prints and never runs anything.
# Create the project, link billing and set a budget in the console (or run these yourself),
# then create a gcloud configuration for the sample.
# Usage: PROJECT_ID=... BILLING_ACCOUNT=... [FOLDER_ID=...] infra/00-project.reference.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
DRY_RUN=1

PROJECT_ID="${PROJECT_ID:-your-project-id}"
BILLING_ACCOUNT="${BILLING_ACCOUNT:-0X0X0X-0X0X0X-0X0X0X}"
ACCOUNT="${ACCOUNT:-you@example.com}"
parent=()
if [ -n "${FOLDER_ID:-}" ]; then parent=(--folder="$FOLDER_ID"); fi

log "Reference only: these commands are printed, not run."
run gcloud projects create "$PROJECT_ID" --name=mcp-v2-gke "${parent[@]}" --quiet
run gcloud billing projects link "$PROJECT_ID" --billing-account="$BILLING_ACCOUNT" --quiet
run gcloud billing budgets create --billing-account="$BILLING_ACCOUNT" --display-name="mcp-v2-gke monthly" \
  --budget-amount=500USD --calendar-period=month --filter-projects="projects/$PROJECT_ID" \
  --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0 --quiet
run gcloud config configurations create "$GCLOUD_CONFIG" --no-activate --quiet
run gcloud config set account "$ACCOUNT" --configuration="$GCLOUD_CONFIG" --quiet
run gcloud config set project "$PROJECT_ID" --configuration="$GCLOUD_CONFIG" --quiet
