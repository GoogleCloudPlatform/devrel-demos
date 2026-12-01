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

# Let the L4 node pool use every zone in L4_ZONES, with at most one node in total, and
# let the cluster autoscaler take whichever of those zones has capacity (location
# policy ANY). Run it after changing L4_ZONES for an existing pool; 30-cluster.sh creates new
# pools this way. The pool keeps zero nodes until a Pod needs a GPU.
# Usage: [DRY_RUN=1] infra/35-l4-zones.sh
set -euo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
check_target

sorted() { sed 's/[,;]/\n/g' | sed '/^$/d' | sort | paste -sd, -; }

have=""
if [ "$DRY_RUN" != "1" ]; then
  have="$(gcloud container node-pools describe l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
    --format="value(locations.list())" | sorted)"
fi
want="$(printf '%s' "$L4_ZONES" | sorted)"

if [ -n "$have" ] && [ "$have" = "$want" ]; then
  log "node pool l4 already uses $want"
else
  run gcloud container node-pools update l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
    --node-locations="$L4_ZONES" --quiet
fi

# Switch from per-zone limits to a total limit: set the per-zone minimum and maximum
# to 0 in the same update, so only the total limits (0 to 1 node) apply.
run gcloud container node-pools update l4 --cluster="$CLUSTER" --location="$ZONE" --project="$PROJECT_ID" \
  --enable-autoscaling --min-nodes=0 --max-nodes=0 --total-min-nodes=0 --total-max-nodes=1 \
  --location-policy=ANY --quiet
