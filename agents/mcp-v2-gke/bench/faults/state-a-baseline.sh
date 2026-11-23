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

# Fault state A, the baseline: loadgen at its baseline concurrency and no fault.
# Records bench/state/a.json. BASELINE_CONCURRENCY overrides the default of 12.
# Usage: [DRY_RUN=1] bench/faults/state-a-baseline.sh
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
. "$(dirname "$0")/common.sh"
check_context

loadgen_baseline

out="$STATE_DIR/a.json"
printf '+ record the baseline in %s\n' "$(rel "$out")" >&2
if [ "$DRY_RUN" != "1" ]; then
  mkdir -p "$STATE_DIR"
  printf '{\n  "state": "a",\n  "namespace": "%s",\n  "loadgen_concurrency": %d,\n  "recorded_at": "%s"\n}\n' \
    "$APPS_NS" "$BASELINE_CONCURRENCY" "$(utc_now)" >"$out.tmp"
  write_state a.json
fi
