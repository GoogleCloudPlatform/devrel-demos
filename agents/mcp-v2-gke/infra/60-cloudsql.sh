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

# Cloud SQL for PostgreSQL for the runbook database behind MCP Toolbox.
# IAM database login is on; the toolbox service account becomes a database user.
# Cloud SQL for PostgreSQL names that user after the service account's email
# without the .gserviceaccount.com suffix (toolbox@PROJECT_ID.iam), and Toolbox
# logs in under that name (toolbox/tools.yaml); make seed grants it SELECT.
# The built-in postgres password is only for the seed Job: it goes straight into a
# Kubernetes Secret and is never printed or written to disk. Needs the cluster (30-cluster.sh).
# Usage: [DRY_RUN=1] infra/60-cloudsql.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

DB="runbooks"
IAM_USER="toolbox@$PROJECT_ID.iam"

if exists gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT_ID" --format="value(name)"; then
  log "Cloud SQL instance $SQL_INSTANCE exists"
else
  pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  printf '+ %s\n' "kubectl -n toolbox create secret generic cloudsql-postgres --from-file=password=/dev/stdin (value hidden)" >&2
  if [ "$DRY_RUN" != "1" ]; then
    kubectl create namespace toolbox --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    printf '%s' "$pw" | kubectl -n toolbox create secret generic cloudsql-postgres --from-file=password=/dev/stdin \
      --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  fi
  run_masked "$pw" gcloud sql instances create "$SQL_INSTANCE" --database-version=POSTGRES_17 --edition=enterprise \
    --tier=db-g1-small --region="$REGION" --database-flags=cloudsql.iam_authentication=on \
    --root-password="$pw" --project="$PROJECT_ID" --quiet
fi

if exists gcloud sql databases describe "$DB" --instance="$SQL_INSTANCE" --project="$PROJECT_ID" --format="value(name)"; then
  log "database $DB exists"
else
  run gcloud sql databases create "$DB" --instance="$SQL_INSTANCE" --project="$PROJECT_ID" --quiet
fi

if exists gcloud sql users describe "$IAM_USER" --instance="$SQL_INSTANCE" --project="$PROJECT_ID" --format="value(name)"; then
  log "database user $IAM_USER exists"
else
  run gcloud sql users create "$IAM_USER" --instance="$SQL_INSTANCE" --type=cloud_iam_service_account \
    --project="$PROJECT_ID" --quiet
fi
