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

# Deploy Agent Sandbox for code mode (make deploy-sandbox):
#   1. check that the cluster serves the Agent Sandbox API version the
#      manifests and the agent's client use (v1beta1), a read
#   2. apply k8s/sandbox: the code-runner template and warm pool, the sandbox
#      router and its network policy
#   3. wait for the router and the warm pool
# Every image in k8s/sandbox is pinned by digest, so there is no overlay.
# DRY_RUN=1 prints the commands and the rendered manifests, and changes nothing.
# Usage: [DRY_RUN=1] tools/deploy_sandbox.sh
set -euo pipefail
# shellcheck source=SCRIPTDIR/../infra/lib.sh
. "$(dirname "$0")/../infra/lib.sh"

NS="sandbox"
API_VERSION="v1beta1"
base="$DEMO_DIR/k8s/sandbox"

for crd in sandboxtemplates.extensions.agents.x-k8s.io sandboxwarmpools.extensions.agents.x-k8s.io \
  sandboxclaims.extensions.agents.x-k8s.io sandboxes.agents.x-k8s.io; do
  read_cmd=(kubectl get crd "$crd" -o 'jsonpath={.spec.versions[?(@.served==true)].name}')
  printf '+ %s\n' "$(quote_cmd "${read_cmd[@]}")" >&2
  if [ "$DRY_RUN" = "1" ]; then continue; fi
  served="$("${read_cmd[@]}" 2>/dev/null || true)"
  [ -n "$served" ] || die "CRD $crd is missing: enable Agent Sandbox on the cluster first (infra/30-cluster.sh)"
  case " $served " in
    *" $API_VERSION "*) log "$crd serves: $served" ;;
    *) die "$crd serves '$served', but the manifests and the agent's client use $API_VERSION" ;;
  esac
done

if [ "$DRY_RUN" = "1" ]; then
  log "DRY_RUN: the manifests that would be applied:"
  kubectl kustomize "$base"
fi
run kubectl apply -k "$base"
if [ "$DRY_RUN" != "1" ]; then
  run kubectl -n "$NS" rollout status deploy/sandbox-router --timeout=180s
  log "waiting for the warm pool's sandboxes"
  run kubectl -n "$NS" wait --for=jsonpath='{.status.readyReplicas}'=2 sandboxwarmpool/code-runner --timeout=600s ||
    log "the warm pool isn't ready yet; make smoke-agent shows its status"
fi
