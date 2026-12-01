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

# Stateless proofs (make stateless-test), run as Jobs in the agent namespace
# that call fleet-ops and MCP Toolbox through the internal Gateway:
#   s1   an approval that one fleet-ops-write replica asks for is applied by
#        another after the first is deleted; a missing token, a token for another
#        audience, a tampered and an expired requestState are all refused.
#        The plan scales chat-api to the replica count it already has, so the
#        fleet doesn't change; S1 deletes one fleet-ops-write pod.
#   s1b  search_runbooks on Toolbox once a second for about two minutes while
#        one of its two pods is deleted: every call must succeed. Each Toolbox
#        pod's log is followed during the run, and the POST requests on its MCP
#        path are counted before and after the deletion, to show that both pods
#        served calls before it and the replacement pod after it.
#   s2   get_pod_status from 4 to 64 workers over 10 minutes while the HPA scales
#        the read backend: p50/p95, errors and requests per replica every 30 s.
#   s3   the sandbox can't write: a program in a code-mode sandbox asks the
#        agent's bridge for apply_change_plan (refused: not a read tool), then
#        calls fleet-ops and the GKE MCP endpoint directly (blocked by the
#        sandbox's network policy, or refused for lack of credentials).
#   s4   sandbox egress: a program probes the internet, the metadata server,
#        cluster DNS, the Kubernetes API, the Gateway address and the bridge;
#        only the bridge may answer.
# s3 and s4 run as kubectl exec in the agent pod (python -m sre_agent.checks),
# because only the agent process can mint run tokens for its bridge; each
# claims one sandbox and releases it. They need make deploy-sandbox and make
# deploy-agent first.
# Each Job's output (JSON lines) is saved in out/stateless/. IMAGE overrides the
# image; by default the Jobs run the image fleet-ops-write runs (make images,
# then make deploy-fleet-ops, puts a new build there). TOOLBOX_ROUTE=prefix
# calls Toolbox on the prefix route (k8s/toolbox/httproute.yaml).
# Usage: [DRY_RUN=1] bench/stateless/stateless-test.sh [s1|s1b|s2|s3|s4|all]
set -euo pipefail
# shellcheck source=SCRIPTDIR/../faults/common.sh
. "$(dirname "$0")/../faults/common.sh"

which="${1:-all}"
case "$which" in
  s1 | s1b | s2 | s3 | s4 | all) ;;
  *) die "usage: $0 [s1|s1b|s2|s3|s4|all]" ;;
esac
wants() { [ "$which" = "$1" ] || [ "$which" = "all" ]; }
check_context

STATELESS_DIR="$(cd "$(dirname "$0")" && pwd)"
JOBS_DIR="$DEMO_DIR/k8s/fleet-ops/jobs"
TOOLBOX_JOBS_DIR="$DEMO_DIR/k8s/toolbox/jobs"
OUT_DIR="$DEMO_DIR/out/stateless"
TEST_NS="agent"
FLEET_NS="fleet-ops"
TOOLBOX_NS="toolbox"
# The path Toolbox itself sees in both route modes, which its request log shows.
TOOLBOX_BACKEND_PATH="/mcp/sre"

# job_image: $IMAGE, else the image fleet-ops-write runs now (not read under
# DRY_RUN), else the tag make images pushes for this fleet/ tree.
job_image() {
  local live=""
  if [ -n "${IMAGE:-}" ]; then
    printf '%s' "$IMAGE"
    return 0
  fi
  if [ "$DRY_RUN" != "1" ]; then
    live="$(kubectl -n "$FLEET_NS" get deploy/fleet-ops-write -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
  fi
  if [ -n "$live" ]; then printf '%s' "$live"; else fleet_image; fi
}

# read_value DEFAULT CMD...: the command's output, or DEFAULT under DRY_RUN
# (the command is printed instead).
read_value() {
  local def="$1"
  shift
  printf '+ %s\n' "$(quote_cmd "$@")" >&2
  if [ "$DRY_RUN" = "1" ]; then
    printf '%s' "$def"
    return 0
  fi
  "$@"
}

image=""
addr=""
if wants s1 || wants s1b || wants s2; then
  if [ "$DRY_RUN" != "1" ]; then
    kubectl -n "$TEST_NS" get serviceaccount stateless-test -o name >/dev/null 2>&1 ||
      die "service account $TEST_NS/stateless-test is missing; run make deploy-fleet-ops first"
  fi
  image="$(job_image)"
  addr="$(read_value GATEWAY_ADDRESS kubectl -n "$FLEET_NS" get gateway mcp-internal -o jsonpath='{.status.addresses[0].value}')"
  [ -n "$addr" ] || die "the Gateway mcp-internal has no address yet (make smoke-fleet-ops shows its status)"
fi

# job_name PROOF: a unique Job name for one run.
job_name() { printf 'stateless-%s-%s' "$1" "$(date -u +%Y%m%d-%H%M%S)"; }

# run_job NAME TEMPLATE TIMEOUT_SECONDS URL [REPLICAS]: create the Job, wait for
# it to finish, save its log, and return 0 if it succeeded.
run_job() {
  local name="$1" template="$2" timeout="$3" job_url="$4" replicas="${5:-}" manifest status waited=0 result=0
  manifest="$(sed -e "s|__NAME__|$name|g" -e "s|__IMAGE__|$image|g" -e "s|__URL__|$job_url|g" \
    -e "s|__REPLICAS__|$replicas|g" "$template")"
  if [ "$DRY_RUN" = "1" ]; then
    log "DRY_RUN: the Job that would be created:"
    printf '%s\n' "$manifest"
  fi
  printf '%s\n' "$manifest" | run kubectl create -f -
  printf '+ %s   # every 5s, up to %ss\n' "kubectl -n $TEST_NS get job $name -o jsonpath='{.status.succeeded}/{.status.failed}'" "$timeout" >&2
  if [ "$DRY_RUN" = "1" ]; then
    printf '+ %s > %s\n' "kubectl -n $TEST_NS logs job/$name --tail=-1" "$(rel "$OUT_DIR")/$name.jsonl" >&2
    return 0
  fi
  log "waiting for $name"
  while :; do
    status="$(kubectl -n "$TEST_NS" get job "$name" -o jsonpath='{.status.succeeded}/{.status.failed}')"
    case "$status" in
      [1-9]*/*) break ;;
      */[1-9]*)
        result=1
        break
        ;;
    esac
    if [ "$waited" -ge "$timeout" ]; then
      log "job $name did not finish within ${timeout}s"
      result=1
      break
    fi
    sleep 5
    waited=$((waited + 5))
  done
  mkdir -p "$OUT_DIR"
  save "$OUT_DIR/$name.jsonl" kubectl -n "$TEST_NS" logs "job/$name" --tail=-1 || true
  log "last lines of $(rel "$OUT_DIR")/$name.jsonl:"
  tail -n 3 "$OUT_DIR/$name.jsonl" >&2 || true
  if [ "$result" -eq 0 ]; then log "$name: passed"; else log "$name: FAILED"; fi
  return "$result"
}

# toolbox_pods: the names of the Toolbox pods, one per line.
toolbox_pods() {
  kubectl -n "$TOOLBOX_NS" get pods -l app=toolbox -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}'
}

# run_s1b: the S1b Job, with each Toolbox pod's log followed while it runs (a
# deleted pod's log is gone once the pod is), then the request counts per pod.
run_s1b() {
  local name logs since p result=0 counts
  local -a before=() after=() followers=()
  name="$(job_name s1b)"
  logs="$OUT_DIR/$name-pods"
  counts="$OUT_DIR/$name-requests.jsonl"
  since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '+ %s   # in the background, one per Toolbox pod, into %s/POD.log\n' \
    "kubectl -n $TOOLBOX_NS logs -f POD -c toolbox --since-time=$since" "$(rel "$logs")" >&2
  if [ "$DRY_RUN" != "1" ]; then
    mkdir -p "$logs"
    mapfile -t before < <(toolbox_pods)
    [ "${#before[@]}" -ge 2 ] || die "S1b needs two Toolbox pods, found ${#before[@]} (make smoke-toolbox shows them)"
    for p in "${before[@]}"; do
      kubectl -n "$TOOLBOX_NS" logs -f "$p" -c toolbox --since-time="$since" >"$logs/$p.log" 2>/dev/null &
      followers+=("$!")
    done
  fi
  run_job "$name" "$TOOLBOX_JOBS_DIR/s1b-job.yaml" 600 "http://$addr$TOOLBOX_PATH" || result=1

  printf '+ %s   # for pods that started during the run\n' \
    "kubectl -n $TOOLBOX_NS logs POD -c toolbox --since-time=$since > $(rel "$logs")/POD.log" >&2
  printf '+ %s > %s\n' "python3 bench/stateless/toolbox_requests.py --summary $(rel "$OUT_DIR")/$name.jsonl --path $TOOLBOX_BACKEND_PATH $(rel "$logs")/*.log" "$(rel "$counts")" >&2
  if [ "$DRY_RUN" = "1" ]; then
    return 0
  fi
  # Give the followers a moment to write the last lines, then stop them.
  sleep 2
  for p in "${followers[@]}"; do kill "$p" 2>/dev/null || true; done
  for p in "${followers[@]}"; do wait "$p" 2>/dev/null || true; done
  mapfile -t after < <(toolbox_pods)
  for p in "${after[@]}"; do
    if [ ! -s "$logs/$p.log" ]; then
      kubectl -n "$TOOLBOX_NS" logs "$p" -c toolbox --since-time="$since" >"$logs/$p.log" 2>/dev/null || true
    fi
  done
  if python3 "$STATELESS_DIR/toolbox_requests.py" --summary "$OUT_DIR/$name.jsonl" \
    --path "$TOOLBOX_BACKEND_PATH" "$logs"/*.log >"$counts"; then
    log "requests per Toolbox pod ($(rel "$counts")):"
  else
    log "requests per Toolbox pod ($(rel "$counts")), check FAILED:"
    result=1
  fi
  cat "$counts" >&2
  if [ "$result" -eq 0 ]; then log "s1b: passed"; else log "s1b: FAILED"; fi
  return "$result"
}

# run_sandbox_check PROOF: S3 or S4 in the agent pod; the report goes to
# out/stateless/stateless-PROOF-TIME.json and its findings to the log.
run_sandbox_check() {
  local proof="$1" name file
  name="$(job_name "$proof")"
  file="$OUT_DIR/$name.json"
  printf '+ %s > %s\n' "$(quote_cmd kubectl -n "$TEST_NS" exec deploy/sre-agent -c agent --request-timeout=300s -- \
    python -m sre_agent.checks "$proof")" "$(rel "$file")" >&2
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  mkdir -p "$OUT_DIR"
  if kubectl -n "$TEST_NS" exec deploy/sre-agent -c agent --request-timeout=300s -- \
    python -m sre_agent.checks "$proof" >"$file"; then
    python3 -c 'import json,sys; [print("  " + f) for f in json.load(open(sys.argv[1])).get("findings", [])]' "$file" >&2 || true
    log "$name: passed"
    return 0
  fi
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); [print("  " + f) for f in d.get("findings", [])]; print("  program:", json.dumps(d.get("program", {}))[:2000])' "$file" >&2 || cat "$file" >&2
  log "$name: FAILED"
  return 1
}

failed=0
if wants s1; then
  replicas="$(read_value 2 kubectl -n "$APPS_NS" get deploy/chat-api -o jsonpath='{.spec.replicas}')"
  run_job "$(job_name s1)" "$JOBS_DIR/s1-mrtr-job.yaml" 600 "http://$addr/mcp" "$replicas" || failed=1
fi
if wants s1b; then
  run_s1b || failed=1
fi
if wants s2; then
  run_job "$(job_name s2)" "$JOBS_DIR/s2-scale-job.yaml" 900 "http://$addr/mcp" || failed=1
fi
if wants s3; then
  run_sandbox_check s3 || failed=1
fi
if wants s4; then
  run_sandbox_check s4 || failed=1
fi
exit "$failed"
