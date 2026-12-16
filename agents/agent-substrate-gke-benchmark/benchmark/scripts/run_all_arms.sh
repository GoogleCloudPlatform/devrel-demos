#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# End-to-end 3-arm apples-to-apples benchmark runner.
# Defaults to live Gemini (LLM_MODE=live, gemini-3.5-flash-lite via GKE Workload Identity)
# across all 3 arms; set LLM_MODE=mock for deterministic offline/CI sweeps.
# Run from your terminal with KUBECONFIG pointing at your Substrate GKE cluster.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BENCH_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
DEMO_DIR="$(cd "${BENCH_DIR}/.." && pwd)"

# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"
bench_init_defaults
bench_init_project_number

if [[ -z "${VENV_PY:-}" ]]; then
  if [[ -x "${DEMO_DIR}/agent/.venv/bin/python" ]]; then
    VENV_PY="${DEMO_DIR}/agent/.venv/bin/python"
  else
    VENV_PY="python3"
  fi
fi

# LLM_MODE: "live" (default: real gemini-3.5-flash-lite across all 3 arms) or "mock" (in-cluster bench-router mock endpoint)
LLM_MODE="${LLM_MODE:-live}"
# DRIVER_MODE: "local" (default: workstation via port-forward) or "in-cluster" (K8s Job in bench-infra, zero port-forward)
DRIVER_MODE="${DRIVER_MODE:-local}"
HOLD_SEC="${HOLD_SEC:-180}"
IDLE_SEC="${IDLE_SEC:-45}"
PHASE_IN_SEC="${PHASE_IN_SEC:-45}"
DUTY_CYCLE="${DUTY_CYCLE:-0.10}"
IDLE_JITTER="${IDLE_JITTER:-0.20}"
MAX_ERROR_PCT="${MAX_ERROR_PCT:-1.0}"
MAX_OVERHEAD_P95_MS="${MAX_OVERHEAD_P95_MS:-2000}"
BISECT_MAX_PROBES="${BISECT_MAX_PROBES:-2}"
BISECT_MIN_GAP="${BISECT_MIN_GAP:-15}"
STEPS_K8S="${STEPS_K8S:-10,25,45,48,50}"
STEPS_A2="${STEPS_A2:-10,25,50}"
STEPS_SUBSTRATE="${STEPS_SUBSTRATE:-25,50,100,150,200,300}"
GKE_SANDBOX="${GKE_SANDBOX:-false}"
K8S_EXTRA_ARGS=()
if [[ "${GKE_SANDBOX}" == "true" ]]; then
  K8S_EXTRA_ARGS+=(--gke-sandbox --worker-node-selector "bench-pool=k8s-gvisor")
fi

if [[ "${LLM_MODE}" == "live" ]]; then
  TIER_NAME="tier2-flash-lite"
  K8S_GENAI_PROXY_URL=""
  GW_GENAI_UPSTREAM=""
elif [[ "${LLM_MODE}" == "mock" ]]; then
  TIER_NAME="tier1-mock"
  K8S_GENAI_PROXY_URL="http://bench-router.bench-infra.svc.cluster.local:8080"
  GW_GENAI_UPSTREAM="http://bench-router.bench-infra.svc.cluster.local:8080"
else
  echo "ERROR: Invalid LLM_MODE='${LLM_MODE}'. Expected 'live' or 'mock'." >&2
  exit 1
fi

RUN_ID="${RUN_ID:-run-${LLM_MODE}-$(date +%Y%m%d-%H%M%S)}"
OUT_ROOT="${BENCH_DIR}/results/${RUN_ID}"
mkdir -p "${OUT_ROOT}"

bench_init_ate_token "bench"
trap bench_cleanup_trap EXIT

echo "=== 0. Verify fixed bench-workers node pool (LLM_MODE=${LLM_MODE}, model=${ADK_MODEL}) ==="
bench_verify_worker_nodes

echo "=== 1. Resolve images (build bench-router, agent & gateway via Cloud Build if needed) ==="
if [[ "${SKIP_BUILD:-false}" != "true" ]]; then
  bench_build_images "${BENCH_DIR}" "${DEMO_DIR}"
fi
bench_resolve_images

echo "=== 2. Deploy bench-infra (stateless K8s HTTP router / optional mock LLM endpoint) ==="
bench_deploy_infra "${BENCH_DIR}"

if [[ "${LLM_MODE}" == "live" ]]; then
  echo "=== 2b. Ensure GKE Workload Identity roles/aiplatform.user for K8s Pods & Substrate Gateway ==="
  bench_ensure_aiplatform_iam "bench-k8s:bench-k8s-sa" "bench-substrate:agent-gateway"
fi

if [[ "${ONLY_ARM_B:-false}" != "true" ]]; then
  # Free 100% of the 3 bench-workers nodes before starting K8s Arms A1 & A2.
  bench_cleanup_substrate_workerpool
  bench_cleanup_k8s_sessions

  echo "=== 3. Arm A1: Standard Kubernetes (Always-On 1 Pod per Session, ${TIER_NAME}, driver=${DRIVER_MODE}) ==="
  A1_COMMON_ARGS=(
    --arm k8s-always-on
    --tier "${TIER_NAME}"
    --namespace bench-k8s
    --steps "${STEPS_K8S}"
    --hold-sec "${HOLD_SEC}"
    --idle-sec "${IDLE_SEC}"
    --phase-in-sec "${PHASE_IN_SEC}"
    --duty-cycle "${DUTY_CYCLE}"
    --jitter "${IDLE_JITTER}"
    --max-error-pct "${MAX_ERROR_PCT}"
    --max-overhead-p95-ms "${MAX_OVERHEAD_P95_MS}"
    --bisect-max-probes "${BISECT_MAX_PROBES}"
    --bisect-min-gap "${BISECT_MIN_GAP}"
    --k8s-agent-image "${AGENT_BEFORE_IMAGE}"
    --k8s-genai-proxy-url "${K8S_GENAI_PROXY_URL}"
    --actor-memory "${ACTOR_MEMORY}"
    --k8s-cpu-request "${K8S_CPU_REQUEST}"
    --k8s-provision-timeout-sec "${K8S_PROVISION_TIMEOUT_SEC}"
    --use-pvc
    ${K8S_EXTRA_ARGS[@]+"${K8S_EXTRA_ARGS[@]}"}
    --bench-alloc-mib "${BENCH_ALLOC_MIB}"
    --adk-model "${ADK_MODEL}"
    --project-id "${PROJECT_ID}"
    --genai-location "${GENAI_LOCATION}"
  )
  if [[ "${DRIVER_MODE}" == "in-cluster" ]]; then
    bench_run_driver_in_cluster "bench-driver-arm-a1" "${OUT_ROOT}/arm-a1-k8s-always-on" \
      --base-url "http://bench-router.bench-infra.svc.cluster.local:8080" \
      "${A1_COMMON_ARGS[@]}"
  else
    bench_start_port_forward "bench-infra" "bench-router" 18090 8080
    "${VENV_PY}" "${BENCH_DIR}/driver/bench_runner.py" \
      --base-url http://127.0.0.1:18090 \
      "${A1_COMMON_ARGS[@]}" \
      --output-dir "${OUT_ROOT}/arm-a1-k8s-always-on"
  fi

  echo "Cleaning up Arm A1 pods before Arm A2..."
  bench_cleanup_k8s_sessions

  echo "=== 4. Arm A2: Standard Kubernetes (Scale-to-Zero on Idle + 1 GiB RWO PVC, ${TIER_NAME}, driver=${DRIVER_MODE}) ==="
  A2_COMMON_ARGS=(
    --arm k8s-scale-to-zero
    --tier "${TIER_NAME}"
    --namespace bench-k8s
    --steps "${STEPS_A2}"
    --hold-sec "${HOLD_SEC}"
    --idle-sec "${IDLE_SEC}"
    --phase-in-sec "${PHASE_IN_SEC}"
    --duty-cycle "${DUTY_CYCLE}"
    --jitter "${IDLE_JITTER}"
    --max-error-pct "${MAX_ERROR_PCT}"
    --max-overhead-p95-ms "${MAX_OVERHEAD_P95_MS}"
    --k8s-agent-image "${AGENT_BEFORE_IMAGE}"
    --k8s-genai-proxy-url "${K8S_GENAI_PROXY_URL}"
    --actor-memory "${ACTOR_MEMORY}"
    --k8s-cpu-request "${K8S_CPU_REQUEST}"
    --k8s-provision-timeout-sec "${K8S_PROVISION_TIMEOUT_SEC}"
    --use-pvc
    ${K8S_EXTRA_ARGS[@]+"${K8S_EXTRA_ARGS[@]}"}
    --bench-alloc-mib "${BENCH_ALLOC_MIB}"
    --adk-model "${ADK_MODEL}"
    --project-id "${PROJECT_ID}"
    --genai-location "${GENAI_LOCATION}"
    --no-stop-on-break
  )
  if [[ "${DRIVER_MODE}" == "in-cluster" ]]; then
    bench_run_driver_in_cluster "bench-driver-arm-a2" "${OUT_ROOT}/arm-a2-k8s-scale-to-zero" \
      --base-url "http://bench-router.bench-infra.svc.cluster.local:8080" \
      "${A2_COMMON_ARGS[@]}"
  else
    "${VENV_PY}" "${BENCH_DIR}/driver/bench_runner.py" \
      --base-url http://127.0.0.1:18090 \
      "${A2_COMMON_ARGS[@]}" \
      --output-dir "${OUT_ROOT}/arm-a2-k8s-scale-to-zero"
    bench_stop_port_forward
  fi

  bench_cleanup_k8s_sessions
else
  echo "=== Skipping Arms A1 & A2 (ONLY_ARM_B=true); cleaning any leftover K8s sessions ==="
  bench_cleanup_k8s_sessions
fi

if [[ "${ONLY_K8S:-false}" != "true" ]]; then
  echo "=== 5. Arm B: Agent Substrate (Multiplexed Actors on Same 3 Nodes, ${TIER_NAME}, driver=${DRIVER_MODE}) ==="
  bench_prepare_substrate_arm "${BENCH_DIR}"
  bench_deploy_gateway "${BENCH_DIR}" "${GW_GENAI_UPSTREAM}" "true"
  ARM_B_COMMON_ARGS=(
    --arm substrate
    --tier "${TIER_NAME}"
    --namespace bench-substrate
    --atespace bench-substrate
    --steps "${STEPS_SUBSTRATE}"
    --hold-sec "${HOLD_SEC}"
    --idle-sec "${IDLE_SEC}"
    --phase-in-sec "${PHASE_IN_SEC}"
    --duty-cycle "${DUTY_CYCLE}"
    --jitter "${IDLE_JITTER}"
    --max-error-pct "${MAX_ERROR_PCT}"
    --max-overhead-p95-ms "${MAX_OVERHEAD_P95_MS}"
    --bisect-max-probes "${BISECT_MAX_PROBES}"
    --bisect-min-gap "${BISECT_MIN_GAP}"
  )
  if [[ "${DRIVER_MODE}" == "in-cluster" ]]; then
    bench_run_driver_in_cluster "bench-driver-arm-b" "${OUT_ROOT}/arm-b-substrate" \
      --base-url "http://agent-gateway.bench-substrate.svc.cluster.local:8080" \
      --ate-token-file "/var/run/bench-ate/token" \
      "${ARM_B_COMMON_ARGS[@]}"
  else
    bench_start_port_forward "bench-substrate" "agent-gateway" 18080 8080
    "${VENV_PY}" "${BENCH_DIR}/driver/bench_runner.py" \
      --base-url http://127.0.0.1:18080 \
      --ate-token-file "${ATE_TOKEN_FILE}" \
      "${ARM_B_COMMON_ARGS[@]}" \
      --output-dir "${OUT_ROOT}/arm-b-substrate"
  fi
else
  echo "=== Skipping Arm B (ONLY_K8S=true) ==="
fi

REPORT_INPUTS=()
[[ -f "${OUT_ROOT}/arm-a1-k8s-always-on/step_summaries.json" ]] && REPORT_INPUTS+=("${OUT_ROOT}/arm-a1-k8s-always-on/step_summaries.json")
[[ -f "${OUT_ROOT}/arm-a2-k8s-scale-to-zero/step_summaries.json" ]] && REPORT_INPUTS+=("${OUT_ROOT}/arm-a2-k8s-scale-to-zero/step_summaries.json")
if [[ -f "${OUT_ROOT}/arm-b-substrate/step_summaries.json" ]]; then
  REPORT_INPUTS+=("${OUT_ROOT}/arm-b-substrate/step_summaries.json")
elif [[ -n "${ARM_B_SUMMARY_PATH:-}" && -f "${ARM_B_SUMMARY_PATH}" ]]; then
  REPORT_INPUTS+=("${ARM_B_SUMMARY_PATH}")
fi

echo "=== 6. Generate Markdown Report & Standalone HTML Dashboard ==="
"${VENV_PY}" "${BENCH_DIR}/driver/generate_report.py" \
  --inputs "${REPORT_INPUTS[@]}" \
  --out-md "${OUT_ROOT}/comparison_report.md" \
  --out-html "${OUT_ROOT}/comparison_dashboard.html"

echo "Done! Report written to:"
echo "  ${OUT_ROOT}/comparison_report.md"
echo "  ${OUT_ROOT}/comparison_dashboard.html"
