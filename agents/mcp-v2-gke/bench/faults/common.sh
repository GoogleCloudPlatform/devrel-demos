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

# Shared setup for the fault scripts. Source it; don't run it.
# The fault scripts change the live cluster through kubectl's current context.
# DRY_RUN=1 prints every command and touches nothing, not even for reads.

FAULTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/../../infra/lib.sh
. "$FAULTS_DIR/../../infra/lib.sh"

# Shared with the scripts that source this file.
# shellcheck disable=SC2034
{
  STATE_DIR="$DEMO_DIR/bench/state"
  APPS_NS="apps"
  INFERENCE_NS="inference"
  GROUND_TRUTH=(python3 "$FAULTS_DIR/ground_truth.py")
  BASELINE_CONCURRENCY="${BASELINE_CONCURRENCY:-12}"
  ROLLOUT_TIMEOUT="${ROLLOUT_TIMEOUT:-300s}"
  # gemma-serve restarts with Recreate and downloads the model again on each start.
  MODEL_ROLLOUT_TIMEOUT="${MODEL_ROLLOUT_TIMEOUT:-1200s}"
}

# rel PATH: PATH relative to the sample folder, for log lines.
rel() { printf '%s' "${1#"$DEMO_DIR"/}"; }

# utc_now: the current time as an RFC 3339 UTC timestamp.
utc_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# check_context: refuse to change a cluster other than the sample's. The expected
# context is the name `gcloud container clusters get-credentials` gives it; set
# KUBE_CONTEXT to accept another name.
check_context() {
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  local current expected
  current="$(kubectl config current-context 2>/dev/null || true)"
  [ -n "$current" ] || die "kubectl has no current context; run: gcloud container clusters get-credentials $CLUSTER --location=$ZONE --project=\$PROJECT_ID --dns-endpoint"
  if [ -n "${PROJECT_ID:-}" ] || [ -n "${KUBE_CONTEXT:-}" ]; then
    expected="${KUBE_CONTEXT:-gke_${PROJECT_ID}_${ZONE}_${CLUSTER}}"
    [ "$current" = "$expected" ] || die "kubectl context is '$current', expected '$expected' (set KUBE_CONTEXT to override)"
  fi
  log "kubectl context: $current"
}

# loadgen_baseline: loadgen back at its baseline concurrency, rollout finished.
loadgen_baseline() {
  run kubectl -n "$APPS_NS" set env deploy/loadgen "CONCURRENCY=$BASELINE_CONCURRENCY"
  run kubectl -n "$APPS_NS" rollout status deploy/loadgen --timeout="$ROLLOUT_TIMEOUT"
}

# live_env NS DEPLOYMENT CONTAINER NAME: the value of env NAME in CONTAINER of
# the live pod template (empty when unset). A read; callers skip it under DRY_RUN.
live_env() {
  kubectl -n "$1" get deploy "$2" \
    -o jsonpath="{.spec.template.spec.containers[?(@.name==\"$3\")].env[?(@.name==\"$4\")].value}"
}

# rollout_env NS DEPLOYMENT CONTAINER NAME VALUE CAUSE: one rollout that sets
# env NAME=VALUE in CONTAINER and records CAUSE as the change cause, which the
# Deployment controller copies to the new ReplicaSet. The same patch stamps the
# pod template with kubectl.kubernetes.io/restartedAt, as `kubectl rollout
# restart` does, so every injection is a new pod template: the Deployment
# creates a new ReplicaSet with a fresh creation time instead of reusing the one
# an earlier injection left behind. Refuses when NAME already has VALUE: a second
# injection would add a revision with the same env, and the ground truth needs
# the good revision right before the bad one. VALUE and CAUSE must not contain
# double quotes or backslashes.
rollout_env() {
  local ns="$1" deploy="$2" container="$3" name="$4" value="$5" cause="$6" patch
  if [ "$DRY_RUN" != "1" ] && [ "$(live_env "$ns" "$deploy" "$container" "$name")" = "$value" ]; then
    die "$deploy already has $name=$value, so the fault is already active; run make reset first"
  fi
  patch="$(printf '{"metadata":{"annotations":{"kubernetes.io/change-cause":"%s"}},"spec":{"template":{"metadata":{"annotations":{"kubectl.kubernetes.io/restartedAt":"%s"}},"spec":{"containers":[{"name":"%s","env":[{"name":"%s","value":"%s"}]}]}}}}' \
    "$cause" "$(utc_now)" "$container" "$name" "$value")"
  run kubectl -n "$ns" patch "deploy/$deploy" --type=strategic -p "$patch"
}

# save FILE CMD...: like run, but writes the command's output to FILE.
save() {
  local file="$1"
  shift
  printf '+ %s > %s\n' "$(quote_cmd "$@")" "$file" >&2
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  "$@" >"$file"
}

# write_state NAME: move NAME.tmp in bench/state into place, so a failed run
# never leaves a half-written ground truth file.
write_state() {
  mv "$STATE_DIR/$1.tmp" "$STATE_DIR/$1"
  log "wrote $(rel "$STATE_DIR/$1")"
}

# fleet_image: the image for one-off Jobs. $IMAGE wins; then the image loadgen runs
# now (not read under DRY_RUN); then the tag `make images` pushes for this fleet/ tree.
fleet_image() {
  if [ -n "${IMAGE:-}" ]; then
    printf '%s' "$IMAGE"
    return 0
  fi
  local live="" tag="${TAG:-}"
  if [ "$DRY_RUN" != "1" ]; then
    live="$(kubectl -n "$APPS_NS" get deploy/loadgen -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
  fi
  if [ -n "$live" ]; then
    printf '%s' "$live"
    return 0
  fi
  require PROJECT_ID
  if [ -z "$tag" ]; then
    tag="$(git -C "$DEMO_DIR" rev-parse --short HEAD:./fleet 2>/dev/null || echo dev)"
    if [ -n "$(git -C "$DEMO_DIR" status --porcelain -- fleet 2>/dev/null)" ]; then tag+="-dirty"; fi
  fi
  printf '%s' "$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/fleet:$tag"
}
