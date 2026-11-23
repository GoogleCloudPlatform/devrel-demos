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

# Network for the cluster: a custom VPC, a node subnet with Private Google Access,
# the proxy-only subnet the internal GKE Gateway needs, Cloud NAT for private nodes,
# and a reserved internal address for the fleet-ops Gateway.
# Usage: [DRY_RUN=1] infra/20-network.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

if exists gcloud compute networks describe "$NETWORK" --project="$PROJECT_ID" --format="value(name)"; then
  log "network $NETWORK exists"
else
  run gcloud compute networks create "$NETWORK" --subnet-mode=custom --project="$PROJECT_ID" --quiet
fi

if exists gcloud compute networks subnets describe "$NODE_SUBNET" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  log "subnet $NODE_SUBNET exists"
else
  run gcloud compute networks subnets create "$NODE_SUBNET" --network="$NETWORK" --region="$REGION" \
    --range=10.10.0.0/20 --enable-private-ip-google-access --project="$PROJECT_ID" --quiet
fi

if exists gcloud compute networks subnets describe "$PROXY_SUBNET" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  log "subnet $PROXY_SUBNET exists"
else
  run gcloud compute networks subnets create "$PROXY_SUBNET" --network="$NETWORK" --region="$REGION" \
    --range=10.10.16.0/23 --purpose=REGIONAL_MANAGED_PROXY --role=ACTIVE --project="$PROJECT_ID" --quiet
fi

if exists gcloud compute routers describe "$ROUTER" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  log "router $ROUTER exists"
else
  run gcloud compute routers create "$ROUTER" --network="$NETWORK" --region="$REGION" --project="$PROJECT_ID" --quiet
fi

if exists gcloud compute routers nats describe "$NAT" --router="$ROUTER" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  log "NAT $NAT exists"
else
  run gcloud compute routers nats create "$NAT" --router="$ROUTER" --region="$REGION" \
    --auto-allocate-nat-external-ips --nat-all-subnet-ip-ranges --project="$PROJECT_ID" --quiet
fi

if exists gcloud compute addresses describe "$VIP_NAME" --region="$REGION" --project="$PROJECT_ID" --format="value(name)"; then
  log "address $VIP_NAME exists"
else
  run gcloud compute addresses create "$VIP_NAME" --purpose=SHARED_LOADBALANCER_VIP --region="$REGION" \
    --subnet="$NODE_SUBNET" --project="$PROJECT_ID" --quiet
fi
