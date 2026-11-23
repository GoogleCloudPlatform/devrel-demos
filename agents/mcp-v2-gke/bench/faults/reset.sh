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

# Undo the fault states: roll gemma-serve back to the good revision in
# bench/state/b.json and chat-api back to the one in bench/state/c.json (when those
# files exist), put loadgen back at its baseline, and delete the log-burst Jobs
# that have finished. A service whose live template no longer has the fault's
# value (the agent already fixed it, for example in T5) is left as it is: its
# good revision may be gone by then, because the fix reused that ReplicaSet
# under a new revision number.
# Usage: [DRY_RUN=1] bench/faults/reset.sh
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
. "$(dirname "$0")/common.sh"
check_context

# undo_fault NAME NS DEPLOYMENT TIMEOUT: roll DEPLOYMENT back to the good revision
# in bench/state/NAME.json if its live template still has the fault's value, then
# move the file to bench/state/history. The rollback gives the good ReplicaSet a
# new revision number, so the recorded one can't be used again; the file stays
# for the record.
undo_fault() {
  local name="$1" ns="$2" deploy="$3" timeout="$4" state good container field bad live
  state="$STATE_DIR/$name.json"
  if [ ! -f "$state" ]; then
    log "no $(rel "$state"), so $deploy stays as it is"
    return 0
  fi
  good="$("${GROUND_TRUTH[@]}" get good_revision <"$state")"
  IFS=$'\t' read -r container field _ bad < <("${GROUND_TRUTH[@]}" change <"$state")
  if [ "$DRY_RUN" != "1" ]; then
    live="$(live_env "$ns" "$deploy" "$container" "$field")"
    if [ "$live" != "$bad" ]; then
      log "$deploy has $field=${live:-<unset>}, not the fault's $bad: already fixed, so no rollback"
      bad=""
    fi
  fi
  if [ -n "$bad" ]; then
    run kubectl -n "$ns" rollout undo "deploy/$deploy" --to-revision="$good"
    run kubectl -n "$ns" rollout status "deploy/$deploy" --timeout="$timeout"
  fi
  run mkdir -p "$STATE_DIR/history"
  run mv "$state" "$STATE_DIR/history/$name-$(date -u +%Y%m%dT%H%M%SZ).json"
}

undo_fault b "$INFERENCE_NS" gemma-serve "$MODEL_ROLLOUT_TIMEOUT"
undo_fault c "$APPS_NS" chat-api "$ROLLOUT_TIMEOUT"

loadgen_baseline

jobs_cmd=(kubectl -n "$APPS_NS" get jobs -l app=log-burst -o json)
printf '+ %s | %s\n' "$(quote_cmd "${jobs_cmd[@]}")" "$(quote_cmd "${GROUND_TRUTH[@]}" finished-jobs)" >&2
if [ "$DRY_RUN" = "1" ]; then
  printf '+ kubectl -n %s delete job <each finished log-burst Job>\n' "$APPS_NS" >&2
else
  finished="$("${jobs_cmd[@]}" | "${GROUND_TRUTH[@]}" finished-jobs)"
  if [ -n "$finished" ]; then
    mapfile -t names <<<"$finished"
    run kubectl -n "$APPS_NS" delete job "${names[@]}"
  else
    log "no finished log-burst Jobs"
  fi
fi
