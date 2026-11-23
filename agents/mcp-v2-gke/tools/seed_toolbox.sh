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

# Load the runbook database (make seed): a Job in the toolbox namespace runs
# psql through the Cloud SQL Auth Proxy as the built-in postgres user and
# applies toolbox/seed.sql, which also grants SELECT to the IAM database user
# of the toolbox service account.
#   1. put toolbox/seed.sql in the toolbox-seed ConfigMap
#   2. create the Job from k8s/toolbox/jobs/seed-job.yaml
#   3. wait for it and save the log of both containers in out/seed/
# Running it again is safe: seed.sql replaces the rows in one transaction.
# The postgres password stays in the cloudsql-postgres Secret that
# infra/60-cloudsql.sh created; it is never printed.
# DRY_RUN=1 prints the commands and the Job, and changes nothing.
# Usage: [DRY_RUN=1] tools/seed_toolbox.sh
set -euo pipefail
# shellcheck source=SCRIPTDIR/../bench/faults/common.sh
. "$(dirname "$0")/../bench/faults/common.sh"
require PROJECT_ID
check_context

NS="toolbox"
OUT_DIR="$DEMO_DIR/out/seed"
TEMPLATE="$DEMO_DIR/k8s/toolbox/jobs/seed-job.yaml"
instance="$PROJECT_ID:$REGION:$SQL_INSTANCE"
# Cloud SQL for PostgreSQL names a service account's database user after its
# email without the .gserviceaccount.com suffix (infra/60-cloudsql.sh).
iam_user="toolbox@$PROJECT_ID.iam"
name="toolbox-seed-$(date -u +%Y%m%d-%H%M%S)"
timeout="${JOB_TIMEOUT:-300}"

if [ "$DRY_RUN" != "1" ]; then
  kubectl -n "$NS" get serviceaccount toolbox -o name >/dev/null 2>&1 ||
    die "service account $NS/toolbox is missing; run make deploy-toolbox first"
  kubectl -n "$NS" get secret cloudsql-postgres -o name >/dev/null 2>&1 ||
    die "secret $NS/cloudsql-postgres is missing; infra/60-cloudsql.sh creates it together with the instance"
fi

# 1. The SQL file as a ConfigMap (labels added locally, then applied).
cm=(kubectl -n "$NS" create configmap toolbox-seed --from-file=seed.sql="$DEMO_DIR/toolbox/seed.sql" --dry-run=client -o yaml)
label=(kubectl label --local -f - app=toolbox-seed series=mcp-v2 -o yaml)
printf '+ %s | %s | kubectl apply -f -\n' "$(quote_cmd "${cm[@]}")" "$(quote_cmd "${label[@]}")" >&2
if [ "$DRY_RUN" != "1" ]; then
  "${cm[@]}" | "${label[@]}" | kubectl apply -f -
fi

# 2. The Job.
manifest="$(sed -e "s|__NAME__|$name|g" -e "s|__INSTANCE__|$instance|g" -e "s|__IAM_USER__|$iam_user|g" "$TEMPLATE")"
if [ "$DRY_RUN" = "1" ]; then
  log "DRY_RUN: the Job that would be created:"
  printf '%s\n' "$manifest"
fi
printf '%s\n' "$manifest" | run kubectl create -f -

# 3. Poll the Job every 5 seconds until it succeeds or fails, or until the
# timeout passes.
printf '+ %s   # every 5s, up to %ss\n' "kubectl -n $NS get job $name -o jsonpath='{.status.succeeded}/{.status.failed}'" "$timeout" >&2
log_cmd=(kubectl -n "$NS" logs "job/$name" --all-containers --prefix --tail=-1)
if [ "$DRY_RUN" = "1" ]; then
  printf '+ %s > %s\n' "$(quote_cmd "${log_cmd[@]}")" "$(rel "$OUT_DIR")/$name.log" >&2
  exit 0
fi
log "waiting for $name"
result=0 waited=0
while :; do
  status="$(kubectl -n "$NS" get job "$name" -o jsonpath='{.status.succeeded}/{.status.failed}')"
  case "$status" in
    [1-9]*/*) break ;;
    */[1-9]*)
      result=1
      break
      ;;
  esac
  if [ "$waited" -ge "$timeout" ]; then
    log "job $name did not finish within ${timeout}s"
    result=1
    break
  fi
  sleep 5
  waited=$((waited + 5))
done
mkdir -p "$OUT_DIR"
save "$OUT_DIR/$name.log" "${log_cmd[@]}" || true
log "last lines of $(rel "$OUT_DIR")/$name.log:"
tail -n 8 "$OUT_DIR/$name.log" >&2 || true
if [ "$result" -eq 0 ]; then
  log "seed: done (Toolbox reads the tables as $iam_user)"
else
  die "seed: FAILED (the log above has the psql and Cloud SQL Auth Proxy lines)"
fi
