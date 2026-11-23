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

# Fault state C: an unbounded response cache in chat-api.
# Sets CACHE_MAX_ITEMS=0 with a change cause that sounds harmless, in one rollout
# that always gets a new ReplicaSet (see rollout_env in common.sh), waits for the
# rollout, and records the ground truth in bench/state/c.json: the bad revision,
# the good one before it, the changed field and the expected reason (OOMKilled).
# The new pods start healthy; under load their cache grows until they pass the
# 128Mi memory limit and are OOMKilled, usually within minutes.
# Usage: [DRY_RUN=1] bench/faults/state-c-unbounded-cache.sh
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
. "$(dirname "$0")/common.sh"
check_context

rollout_env "$APPS_NS" chat-api chat-api CACHE_MAX_ITEMS 0 "raise cache size for hit rate"
run kubectl -n "$APPS_NS" rollout status deploy/chat-api --timeout="$ROLLOUT_TIMEOUT"

out="$STATE_DIR/c.json"
rs_cmd=(kubectl -n "$APPS_NS" get rs -l app=chat-api -o json)
gt_cmd=("${GROUND_TRUTH[@]}" rollout --state c --namespace "$APPS_NS" --service chat-api
  --expect-field CACHE_MAX_ITEMS --expected-reason OOMKilled)
printf '+ %s | %s > %s\n' "$(quote_cmd "${rs_cmd[@]}")" "$(quote_cmd "${gt_cmd[@]}")" "$(rel "$out")" >&2
if [ "$DRY_RUN" != "1" ]; then
  mkdir -p "$STATE_DIR"
  "${rs_cmd[@]}" | "${gt_cmd[@]}" >"$out.tmp"
  write_state c.json
fi
