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

# Enable the APIs the sample uses. The Google-managed MCP servers for GKE, Monitoring,
# Logging and Cloud Trace come up with their product APIs; there is no separate MCP step.
# Usage: [DRY_RUN=1] infra/10-apis.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

apis=(
  container.googleapis.com            # GKE, and the GKE MCP server
  compute.googleapis.com
  monitoring.googleapis.com           # Managed Service for Prometheus, and the Monitoring MCP server
  logging.googleapis.com              # and the Logging MCP server
  cloudtrace.googleapis.com           # and the Cloud Trace MCP server
  telemetry.googleapis.com            # Managed OpenTelemetry for GKE exports traces here
  aiplatform.googleapis.com           # Gemini models for the agent
  sqladmin.googleapis.com             # Cloud SQL for the runbook database
  artifactregistry.googleapis.com
  iam.googleapis.com
  iamcredentials.googleapis.com       # Workload Identity Federation for GKE
  cloudresourcemanager.googleapis.com
)
run gcloud services enable "${apis[@]}" --project="$PROJECT_ID" --quiet
