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

# Artifact Registry for the sample's images, and Docker credentials for it.
# Usage: [DRY_RUN=1] infra/50-artifacts.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

if exists gcloud artifacts repositories describe "$REPO" --location="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  log "repository $REPO exists"
else
  run gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" \
    --description="Images for the MCP v2 on GKE sample" --project="$PROJECT_ID" --quiet
fi

run gcloud auth configure-docker "$REGION-docker.pkg.dev" --quiet
