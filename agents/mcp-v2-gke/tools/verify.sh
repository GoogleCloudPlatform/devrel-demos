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

# Local checks for agents/mcp-v2-gke. Nothing here talks to Google Cloud.
# Usage: tools/verify.sh   (run `make venv` first for shellcheck, PyYAML and pytest)
set -uo pipefail
# The sample's scripts use bash 4 features; stop early on an older bash.
if [ -z "${BASH_VERSINFO[0]:-}" ] || [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf 'error: these scripts need bash 4 or later (this is bash %s). On macOS: brew install bash\n' \
    "${BASH_VERSION:-unknown}" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
export PATH="$HOME/.local/bin:$PATH"
PY="python3"
if [ -x .venv/bin/python ]; then PY=".venv/bin/python"; fi

fail=0
step() { printf '\n== %s\n' "$1"; }
bad() { printf '   FAIL: %s\n' "$1"; fail=1; }
skip() { printf '   skipped: %s\n' "$1"; }

scripts=()
while IFS= read -r -d '' f; do scripts+=("$f"); done < <(find . -name '*.sh' -not -path './.venv/*' -not -path './.git/*' -print0 | sort -z)

step "bash -n on every script"
for f in "${scripts[@]}"; do bash -n "$f" || bad "$f"; done
echo "   checked ${#scripts[@]} scripts"

step "shellcheck"
if [ -x .venv/bin/shellcheck ]; then
  if .venv/bin/shellcheck -x -P infra "${scripts[@]}"; then echo "   ok"; else bad "shellcheck"; fi
else
  skip "run make venv to install shellcheck"
fi

step "license headers"
$PY tools/check_headers.py . || bad "license headers"

step "leak check"
$PY tools/leak_check.py . || bad "leak check"

step "YAML parse"
if $PY -c 'import yaml' 2>/dev/null; then
  $PY tools/check_yaml.py . || bad "YAML parse"
else
  skip "PyYAML missing (make venv)"
fi

step "Python compiles"
py_dirs=()
for d in tools agent bench; do [ -d "$d" ] && py_dirs+=("$d"); done
if $PY -m compileall -q -x '/\.venv/' "${py_dirs[@]}" >/dev/null; then echo "   ok"; else bad "compileall"; fi

step "gcloud flags (gcloud help on every leaf command in infra/)"
if command -v gcloud >/dev/null 2>&1; then
  $PY tools/gcloud_lint.py infra || bad "gcloud lint"
else
  skip "gcloud not found"
fi

step "DRY_RUN of every infra script"
n=0
for f in infra/[0-9]*.sh; do
  [ -e "$f" ] || continue
  n=$((n + 1))
  out="$(PROJECT_ID=example-project DRY_RUN=1 CONFIRM=yes bash "$f" 2>&1)" || { bad "$f"; printf '%s\n' "$out" | tail -5; }
done
echo "   checked $n scripts"

step "DRY_RUN of every fault script (KUBECONFIG=/dev/null keeps kubectl offline)"
n=0
for f in bench/faults/state-*.sh bench/faults/reset.sh; do
  [ -e "$f" ] || continue
  n=$((n + 1))
  args=()
  case "$f" in *state-d-*) args=(120) ;; esac
  out="$(KUBECONFIG=/dev/null PROJECT_ID=example-project DRY_RUN=1 bash "$f" "${args[@]}" 2>&1)" ||
    { bad "$f"; printf '%s\n' "$out" | tail -5; }
done
echo "   checked $n scripts"

step "DRY_RUN of the deploy, seed and proof scripts (offline)"
n=0
for cmd in "tools/deploy_fleet_ops.sh example.com/fleet check" "tools/deploy_toolbox.sh" "tools/seed_toolbox.sh" \
  "tools/deploy_sandbox.sh" "tools/deploy_agent.sh example.com/agent check" \
  "bench/stateless/stateless-test.sh all"; do
  n=$((n + 1))
  # shellcheck disable=SC2086 # the script and its arguments, split on purpose
  out="$(KUBECONFIG=/dev/null PROJECT_ID=example-project DRY_RUN=1 bash $cmd 2>&1)" ||
    { bad "$cmd"; printf '%s\n' "$out" | tail -5; }
done
echo "   checked $n scripts"

step "DRY_RUN of the benchmark orchestrator, every phase (offline)"
if $PY -c 'import yaml' 2>/dev/null; then
  n=0
  for phase in pilot main frontier smoke; do
    n=$((n + 1))
    out="$(KUBECONFIG=/dev/null PROJECT_ID=example-project FRONTIER_MODEL=example-frontier-model DRY_RUN=1 \
      $PY bench/orchestrate.py --phase "$phase" 2>&1)" || { bad "bench/orchestrate.py --phase $phase"; printf '%s\n' "$out" | tail -5; }
  done
  echo "   checked $n phases"
else
  skip "PyYAML missing (make venv)"
fi

step "Go (fleet/)"
if [ -f fleet/go.mod ]; then
  if (cd fleet && go vet ./... && go test ./...); then echo "   ok"; else bad "go vet/test"; fi
else
  skip "no Go module yet"
fi

step "pytest"
test_dirs=()
for d in tools/tests agent/tests bench/tests; do [ -d "$d" ] && test_dirs+=("$d"); done
if [ ${#test_dirs[@]} -eq 0 ]; then
  skip "no tests yet"
elif $PY -c 'import pytest' 2>/dev/null; then
  $PY -m pytest -q "${test_dirs[@]}" || bad "pytest"
else
  skip "pytest missing (make venv)"
fi

step "Kubernetes manifests (kustomize + kubeconform)"
if [ -d k8s ]; then
  if ! command -v kubectl >/dev/null 2>&1 || ! command -v kubeconform >/dev/null 2>&1; then
    skip "kubectl or kubeconform not found"
  else
    # KUBECONFIG=/dev/null: kustomize needs no cluster, and kubectl can't reach one.
    while IFS= read -r -d '' k; do
      dir="$(dirname "$k")"
      if KUBECONFIG=/dev/null kubectl kustomize "$dir" | kubeconform -strict -summary -ignore-missing-schemas -; then :; else bad "$dir"; fi
    done < <(find k8s -name kustomization.yaml -print0 | sort -z)
    # Plain manifests that no kustomization includes, such as k8s/namespaces.yaml.
    for f in k8s/*.yaml; do
      [ -f "$f" ] || continue
      kubeconform -strict -summary "$f" || bad "$f"
    done
    # Job templates the fault scripts fill in, checked with sample values.
    for f in bench/faults/*.yaml; do
      [ -f "$f" ] || continue
      sed -e 's/__NAME__/log-burst-check/g' -e 's|__IMAGE__|example.com/fleet:check|g' -e 's/__N__/120/g' "$f" |
        kubeconform -strict -summary - || bad "$f"
    done
    # Job templates make stateless-test and make seed fill in.
    for f in k8s/fleet-ops/jobs/*.yaml k8s/toolbox/jobs/*.yaml; do
      [ -f "$f" ] || continue
      sed -e 's/__NAME__/stateless-check/g' -e 's|__IMAGE__|example.com/fleet:check|g' \
        -e 's|__URL__|http://10.10.0.10/mcp|g' -e 's/__REPLICAS__/2/g' \
        -e 's/__INSTANCE__/example-project:us-central1:runbooks/g' -e 's/__IAM_USER__/toolbox@example-project.iam/g' "$f" |
        kubeconform -strict -summary - || bad "$f"
    done
    # The overlays the deploy scripts' dry runs above wrote, with sample values.
    for overlay in fleet-ops agent; do
      [ -f "out/deploy/$overlay/kustomization.yaml" ] || continue
      if KUBECONFIG=/dev/null kubectl kustomize "out/deploy/$overlay" | kubeconform -strict -summary -ignore-missing-schemas -; then :; else
        bad "out/deploy/$overlay"
      fi
    done
    # The Toolbox overlay with the prefix route, then the default one, which
    # stays in out/deploy/toolbox.
    for route in prefix rewrite; do
      if TOOLBOX_ROUTE="$route" KUBECONFIG=/dev/null PROJECT_ID=example-project DRY_RUN=1 bash tools/deploy_toolbox.sh >/dev/null 2>&1 &&
        KUBECONFIG=/dev/null kubectl kustomize out/deploy/toolbox | kubeconform -strict -summary -ignore-missing-schemas -; then :; else
        bad "out/deploy/toolbox (TOOLBOX_ROUTE=$route)"
      fi
    done
  fi
else
  skip "no manifests yet"
fi

echo
if [ "$fail" -eq 0 ]; then echo "verify: all checks passed"; else echo "verify: FAILED"; fi
exit "$fail"
