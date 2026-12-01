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

# Read-only smoke check of the apps namespace: rollout status of chat-api and
# loadgen, their pods, and the last loadgen log lines (one progress line every
# 30 seconds). Every step runs even if an earlier one fails.
# Usage: tools/smoke_apps.sh
set -uo pipefail
export PATH="$HOME/.local/bin:$PATH"

NS="apps"
fail=0
section() { printf '\n== %s\n' "$*"; }

for d in chat-api loadgen; do
  section "rollout status deploy/$d"
  kubectl -n "$NS" rollout status "deploy/$d" --timeout=60s || fail=1
done

section "pods"
kubectl -n "$NS" get pods -o wide --request-timeout=20s || fail=1

section "last 20 loadgen log lines"
kubectl -n "$NS" logs deploy/loadgen --tail=20 --request-timeout=20s || fail=1

exit "$fail"
