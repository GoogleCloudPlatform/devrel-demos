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

# Service accounts and roles. Workloads reach Google APIs through Workload Identity
# Federation for GKE: each Kubernetes service account impersonates one service account.
# The sandbox gets no service account at all: code mode reaches tools through the agent.
# Usage: [DRY_RUN=1] infra/40-iam.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

SA_DOMAIN="$PROJECT_ID.iam.gserviceaccount.com"
WI_POOL="$PROJECT_ID.svc.id.goog"

create_sa() {
  local name="$1" display="$2"
  if exists gcloud iam service-accounts describe "$name@$SA_DOMAIN" --project="$PROJECT_ID" --format="value(email)"; then
    log "service account $name exists"
  else
    run gcloud iam service-accounts create "$name" --display-name="$display" --project="$PROJECT_ID" --quiet
  fi
}

grant() {
  local name="$1" role="$2"
  retry 6 run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:$name@$SA_DOMAIN" --role="$role" --condition=None --format=none --quiet
}

# bind_ksa GSA NAMESPACE KSA: let a Kubernetes service account impersonate a service account.
bind_ksa() {
  local name="$1" ns="$2" ksa="$3"
  retry 6 run gcloud iam service-accounts add-iam-policy-binding "$name@$SA_DOMAIN" \
    --member="serviceAccount:${WI_POOL}[${ns}/${ksa}]" --role=roles/iam.workloadIdentityUser \
    --format=none --project="$PROJECT_ID" --quiet
}

create_sa sre-agent "MCP v2 SRE agent"
create_sa fleet-ops "MCP v2 fleet-ops MCP server"
create_sa toolbox "MCP v2 MCP Toolbox"

# The agent: Gemini, the Google-managed MCP servers (read tools), traces.
for role in roles/aiplatform.user roles/mcp.toolUser roles/container.viewer roles/monitoring.viewer \
  roles/logging.viewer roles/cloudtrace.user; do
  grant sre-agent "$role"
done
# fleet-ops reads vLLM and chat-api metrics through PromQL.
grant fleet-ops roles/monitoring.viewer
# Toolbox connects to Cloud SQL and logs in as an IAM database user.
grant toolbox roles/cloudsql.client
grant toolbox roles/cloudsql.instanceUser

bind_ksa sre-agent agent sre-agent
bind_ksa fleet-ops fleet-ops fleet-ops-read
bind_ksa fleet-ops fleet-ops fleet-ops-write
bind_ksa toolbox toolbox toolbox
