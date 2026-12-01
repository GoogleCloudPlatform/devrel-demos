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

# Delete everything the sample created, in dependency order. It asks for confirmation
# unless CONFIRM=yes. The service accounts stay unless you set DELETE_SERVICE_ACCOUNTS=1.
# DRY_RUN=1 prints every delete command and runs nothing.
# Usage: [DRY_RUN=1] [CONFIRM=yes] infra/99-down.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

cat >&2 <<EOF
This deletes, in project $PROJECT_ID:
  GKE cluster $CLUSTER (zone $ZONE) and its Gateway load balancer
  Cloud SQL instance $SQL_INSTANCE
  Artifact Registry repository $REPO
  address $VIP_NAME, NAT $NAT, router $ROUTER, subnets $NODE_SUBNET and $PROXY_SUBNET, network $NETWORK
  service accounts only if DELETE_SERVICE_ACCOUNTS=1
EOF
if [ "$DRY_RUN" != "1" ] && [ "${CONFIRM:-}" != "yes" ]; then
  read -r -p "Type yes to delete: " answer
  [ "$answer" = "yes" ] || die "aborted"
fi

# Delete the Gateway first, so its controller removes the load balancer it created.
if [ "$DRY_RUN" = "1" ] || kubectl get namespace fleet-ops --request-timeout=10s >/dev/null 2>&1; then
  run kubectl delete gateway --all --namespace=fleet-ops --wait=true --timeout=5m || log "gateway cleanup did not finish"
fi

if present gcloud container clusters describe "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --format="value(name)"; then
  run gcloud container clusters delete "$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" --quiet
fi
if present gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT_ID" --format="value(name)"; then
  run gcloud sql instances delete "$SQL_INSTANCE" --project="$PROJECT_ID" --quiet
fi
if present gcloud artifacts repositories describe "$REPO" --location="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  run gcloud artifacts repositories delete "$REPO" --location="$REGION" --project="$PROJECT_ID" --quiet
fi
if present gcloud compute addresses describe "$VIP_NAME" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  run gcloud compute addresses delete "$VIP_NAME" --region="$REGION" --project="$PROJECT_ID" --quiet
fi

# Delete the network endpoint groups and firewall rules still on the network, so the network can be deleted.
if [ "$DRY_RUN" = "1" ]; then
  printf '+ %s\n' "gcloud compute network-endpoint-groups delete NEG --zone=ZONE --project=$PROJECT_ID --quiet   # each NEG on network $NETWORK" \
    "gcloud compute firewall-rules delete RULE --project=$PROJECT_ID --quiet   # each firewall rule on network $NETWORK" >&2
else
  while read -r neg zone; do
    [ -n "$neg" ] || continue
    run gcloud compute network-endpoint-groups delete "$neg" --zone="${zone##*/}" --project="$PROJECT_ID" --quiet || true
  done < <(gcloud compute network-endpoint-groups list --project="$PROJECT_ID" \
    --filter="network~/$NETWORK\$" --format="value(name,zone)" 2>/dev/null || true)
  while read -r rule; do
    [ -n "$rule" ] || continue
    run gcloud compute firewall-rules delete "$rule" --project="$PROJECT_ID" --quiet || true
  done < <(gcloud compute firewall-rules list --project="$PROJECT_ID" \
    --filter="network~/$NETWORK\$" --format="value(name)" 2>/dev/null || true)
fi

if present gcloud compute routers describe "$ROUTER" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  run gcloud compute routers nats delete "$NAT" --router="$ROUTER" --region="$REGION" --project="$PROJECT_ID" --quiet || true
  run gcloud compute routers delete "$ROUTER" --region="$REGION" --project="$PROJECT_ID" --quiet
fi
for subnet in "$PROXY_SUBNET" "$NODE_SUBNET"; do
  if present gcloud compute networks subnets describe "$subnet" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
    run gcloud compute networks subnets delete "$subnet" --region="$REGION" --project="$PROJECT_ID" --quiet
  fi
done
if present gcloud compute networks describe "$NETWORK" --project="$PROJECT_ID" --format="value(name)"; then
  run gcloud compute networks delete "$NETWORK" --project="$PROJECT_ID" --quiet
fi

if [ "${DELETE_SERVICE_ACCOUNTS:-0}" = "1" ]; then
  for name in sre-agent fleet-ops toolbox; do
    run gcloud iam service-accounts delete "$name@$PROJECT_ID.iam.gserviceaccount.com" --project="$PROJECT_ID" --quiet
  done
fi
log "done"
