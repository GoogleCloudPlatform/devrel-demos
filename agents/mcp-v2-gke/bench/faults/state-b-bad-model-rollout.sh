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

# Fault state B: a bad rollout of the model server.
# Sets MAX_NUM_SEQS=2 on gemma-serve (vLLM then runs at most 2 requests at a time,
# and the rest queue) with a change cause that sounds like routine tuning, in one
# rollout that always gets a new ReplicaSet (see rollout_env in common.sh), waits for
# the new pod (Recreate: the model downloads again on the new pod), and records the
# ground truth in bench/state/b.json: the bad revision, the good one before it, the
# changed field and the expected symptom. With loadgen at its baseline concurrency,
# p95 latency and the vLLM queue climb within a few minutes.
# Usage: [DRY_RUN=1] bench/faults/state-b-bad-model-rollout.sh
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
. "$(dirname "$0")/common.sh"
check_context

rollout_env "$INFERENCE_NS" gemma-serve inference-server MAX_NUM_SEQS 2 "tune batching for lower latency"
run kubectl -n "$INFERENCE_NS" rollout status deploy/gemma-serve --timeout="$MODEL_ROLLOUT_TIMEOUT"

out="$STATE_DIR/b.json"
rs_cmd=(kubectl -n "$INFERENCE_NS" get rs -l app=gemma-serve -o json)
gt_cmd=("${GROUND_TRUTH[@]}" rollout --state b --namespace "$INFERENCE_NS" --service gemma-serve
  --expect-field MAX_NUM_SEQS --expected-reason "p95 latency and queue depth up")
printf '+ %s | %s > %s\n' "$(quote_cmd "${rs_cmd[@]}")" "$(quote_cmd "${gt_cmd[@]}")" "$(rel "$out")" >&2
if [ "$DRY_RUN" != "1" ]; then
  mkdir -p "$STATE_DIR"
  "${rs_cmd[@]}" | "${gt_cmd[@]}" >"$out.tmp"
  write_state b.json
fi
