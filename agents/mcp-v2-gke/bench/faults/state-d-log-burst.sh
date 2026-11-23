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

# Fault state D: a Job that writes exactly N structured error log lines (N is 120
# for d120, 1200 for d1200), for the log-counting tasks. Waits for the Job, then records
# bench/state/dN.json: the window t0..t1 (Job start minus 30 seconds to Job end
# plus 30 seconds), the burst_id and the exact counts. The counts come from the
# log lines themselves and must match the summary the Job left in its termination
# message.
# IMAGE overrides the image; by default the Job runs the image loadgen runs.
# Usage: [DRY_RUN=1] bench/faults/state-d-log-burst.sh 120|1200
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
. "$(dirname "$0")/common.sh"

N="${1:-}"
case "$N" in
  120 | 1200) ;;
  *) die "usage: $0 120|1200" ;;
esac
check_context

name="log-burst-$N-$(date -u +%Y%m%d-%H%M%S)"
image="$(fleet_image)"
manifest="$(sed -e "s|__NAME__|$name|g" -e "s|__IMAGE__|$image|g" -e "s|__N__|$N|g" "$FAULTS_DIR/log-burst-job.yaml")"
if [ "$DRY_RUN" = "1" ]; then
  log "DRY_RUN: the Job manifest that would be applied:"
  printf '%s\n' "$manifest"
fi
printf '%s\n' "$manifest" | run kubectl apply -f -

# Poll the Job every 5 seconds until it succeeds, and stop early if it fails.
timeout="${JOB_TIMEOUT:-360}"
printf '+ %s   # every 5s, up to %ss\n' "kubectl -n $APPS_NS get job $name -o jsonpath='{.status.succeeded}/{.status.failed}'" "$timeout" >&2
if [ "$DRY_RUN" != "1" ]; then
  waited=0
  while :; do
    status="$(kubectl -n "$APPS_NS" get job "$name" -o jsonpath='{.status.succeeded}/{.status.failed}')"
    case "$status" in
      [1-9]*/*) break ;;
      */[1-9]*)
        kubectl -n "$APPS_NS" logs "job/$name" --tail=20 >&2 || true
        die "job $name failed"
        ;;
    esac
    [ "$waited" -lt "$timeout" ] || die "job $name did not finish within ${timeout}s"
    sleep 5
    waited=$((waited + 5))
  done
  log "job $name succeeded"
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
save "$tmp/job.json" kubectl -n "$APPS_NS" get job "$name" -o json
save "$tmp/pods.json" kubectl -n "$APPS_NS" get pods -l "job-name=$name" -o json
save "$tmp/logs.txt" kubectl -n "$APPS_NS" logs "job/$name" --tail=-1

out="$STATE_DIR/d$N.json"
gt_cmd=("${GROUND_TRUTH[@]}" burst --n "$N" --job "$tmp/job.json" --pods "$tmp/pods.json")
printf '+ %s < %s > %s\n' "$(quote_cmd "${gt_cmd[@]}")" "$tmp/logs.txt" "$(rel "$out")" >&2
if [ "$DRY_RUN" != "1" ]; then
  mkdir -p "$STATE_DIR"
  "${gt_cmd[@]}" <"$tmp/logs.txt" >"$out.tmp"
  write_state "d$N.json"
fi
