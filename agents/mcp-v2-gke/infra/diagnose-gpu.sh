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

# Read-only diagnosis for when gemma-serve stays Pending: the pod's scheduling and
# autoscaler events, the L4 node pool and the errors of its
# instance group (stockouts and quota show up there), the cluster autoscaler's
# recent decisions, and the GPU quotas. It changes nothing.
# DRY_RUN=1 lists the reads and runs none of them, like the other scripts.
# Usage: [DRY_RUN=1] infra/diagnose-gpu.sh
set -uo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
require PROJECT_ID

if [ "$DRY_RUN" = "1" ]; then
  log "DRY_RUN: these reads would run (nothing is called):"
  printf '  %s\n' "kubectl -n inference get pods / describe pods -l app=gemma-serve" \
    "kubectl get nodes" \
    "gcloud container node-pools describe l4 --cluster=$CLUSTER --location=$ZONE --project=$PROJECT_ID" \
    "gcloud compute instance-groups managed list-errors (each L4 instance group, in its own zone)" \
    "gcloud logging read (cluster autoscaler decisions, last hour)" \
    "gcloud compute regions describe $REGION (GPU quotas)" >&2
  exit 0
fi

section() { printf '\n== %s\n' "$*"; }
events() { sed -n '/^Events:/,$p' | tail -n "${1:-20}"; }

section "gemma-serve pod and its events"
kubectl -n inference get pods -l app=gemma-serve -o wide
kubectl -n inference describe pods -l app=gemma-serve | events 25

section "nodes"
kubectl get nodes -L cloud.google.com/gke-nodepool,cloud.google.com/gke-accelerator

section "L4 node pool"
gcloud container node-pools describe l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
  --format="yaml(status,statusMessage,autoscaling,config.machineType,config.accelerators,locations)"

section "L4 instance group errors (last 5)"
urls="$(gcloud container node-pools describe l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
  --format="value(instanceGroupUrls)" 2>/dev/null || true)"
for url in ${urls//;/ }; do
  # The pool spans several zones; each instance group lives in one of them.
  mig="${url##*/}"
  mig_zone="${url#*/zones/}"
  mig_zone="${mig_zone%%/*}"
  echo "-- $mig ($mig_zone)"
  gcloud compute instance-groups managed list-errors "$mig" --zone="$mig_zone" --project="$PROJECT_ID" --limit=5 \
    --format="table(timestamp,error.code,error.message)"
done

section "cluster autoscaler decisions (last hour, newest first)"
gcloud logging read 'log_id("container.googleapis.com/cluster-autoscaler-visibility")' --project="$PROJECT_ID" \
  --freshness=1h --limit=5 --format="json(timestamp,jsonPayload.noDecisionStatus,jsonPayload.decision,jsonPayload.resultInfo)"

section "GPU quotas"
read -r -d '' quota_py <<'PY' || true
import json, sys
scope = sys.argv[1]
rows = [q for q in json.load(sys.stdin).get("quotas", []) if "GPU" in q["metric"] or "L4" in q["metric"]]
for q in rows:
    print(f"  {scope}: {q['metric']}: {q.get('usage', 0):g} used of {q.get('limit', 0):g}")
if not rows:
    print(f"  {scope}: no GPU quotas reported")
PY
gcloud compute regions describe "$REGION" --project="$PROJECT_ID" --format="json(quotas)" | python3 -c "$quota_py" "$REGION"
gcloud compute project-info describe --project="$PROJECT_ID" --format="json(quotas)" | python3 -c "$quota_py" project
