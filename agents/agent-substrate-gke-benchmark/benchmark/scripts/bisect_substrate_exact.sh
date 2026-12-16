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

# Binary-searches Arm B (Agent Substrate) between LO (known PASS, default 300)
# and HI (known FAIL, default 325) until HI - LO <= MIN_GAP.
# Cleans Actors + restarts agent-gateway between probes for an isolated Atespace,
# merges every probe into results/${RUN_ID}/arm-b-substrate/step_summaries.json,
# and regenerates the Markdown and HTML reports.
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

DRIVER_MODE="${DRIVER_MODE:-local}"
LLM_MODE="${LLM_MODE:-live}"
if [[ "${LLM_MODE}" == "live" ]]; then
  TIER_NAME="tier2-flash-lite"
  GW_GENAI_UPSTREAM=""
elif [[ "${LLM_MODE}" == "mock" ]]; then
  TIER_NAME="tier1-mock"
  GW_GENAI_UPSTREAM="http://bench-router.bench-infra.svc.cluster.local:8080"
else
  echo "ERROR: Invalid LLM_MODE='${LLM_MODE}'. Expected 'live' or 'mock'." >&2
  exit 1
fi
LO="${LO:-300}"
HI="${HI:-325}"
# Default MIN_GAP=5 avoids chasing ±50-100 ms single-sample p95 noise;
# set MIN_GAP=1 to search down to adjacent integers.
MIN_GAP="${MIN_GAP:-5}"
HOLD_SEC="${HOLD_SEC:-600}"
IDLE_SEC="${IDLE_SEC:-240}"
PHASE_IN_SEC="${PHASE_IN_SEC:-240}"
IDLE_JITTER="${IDLE_JITTER:-0.20}"
DUTY_CYCLE="${DUTY_CYCLE:-0.02}"
IDLE_AFTER="${IDLE_AFTER:-500ms}"
MAX_ERROR_PCT="${MAX_ERROR_PCT:-1.0}"
MAX_OVERHEAD_P95_MS="${MAX_OVERHEAD_P95_MS:-2000}"

RUN_ID="${RUN_ID:-run-gvisor}"
RUNC_RUN_ID="${RUNC_RUN_ID:-run-runc}"
RUN_ROOT="${BENCH_DIR}/results/${RUN_ID}"
RUNC_ROOT="${BENCH_DIR}/results/${RUNC_RUN_ID}"

bench_init_ate_token "bench-bisect"
trap bench_cleanup_trap EXIT

echo "=== 1. Verify bench-workers & resolve existing images (binary search LO=${LO} .. HI=${HI}) ==="
bench_verify_worker_nodes
bench_resolve_images
bench_cleanup_k8s_sessions

echo "=== 2. Ensure bench-workers WorkerPool & bench-coder-v1 Golden Snapshot are ready ==="
bench_prepare_substrate_arm "${BENCH_DIR}"

probe_idx=0
while ((HI - LO > MIN_GAP)); do
  probe_idx=$((probe_idx + 1))
  mid=$(((LO + HI) / 2))
  probe_out="${RUN_ROOT}/arm-b-substrate-bisect-${mid}"
  mkdir -p "${probe_out}"

  echo ""
  echo "=== Probe #${probe_idx}: Testing N=${mid} (current bracket: PASS=${LO}, FAIL=${HI}, min_gap=${MIN_GAP}) ==="
  probe_valid="false"
  passed="false"
  for attempt in 1 2; do
    bench_ensure_fresh_ate_token
    if ((probe_idx > 1 || attempt > 1)); then
      bench_delete_substrate_actors
    fi
    bench_deploy_gateway "${BENCH_DIR}" "${GW_GENAI_UPSTREAM}" "true"
    rm -f "${probe_out}/step_summaries.json" "${probe_out}/turns.jsonl"
    PROBE_ARGS=(
      --arm substrate
      --tier "${TIER_NAME}"
      --namespace bench-substrate
      --atespace bench-substrate
      --steps "${mid}"
      --no-bisect
      --hold-sec "${HOLD_SEC}"
      --idle-sec "${IDLE_SEC}"
      --phase-in-sec "${PHASE_IN_SEC}"
      --jitter "${IDLE_JITTER}"
      --duty-cycle "${DUTY_CYCLE}"
      --max-error-pct "${MAX_ERROR_PCT}"
      --max-overhead-p95-ms "${MAX_OVERHEAD_P95_MS}"
    )
    if [[ "${DRIVER_MODE}" == "in-cluster" ]]; then
      bench_run_driver_in_cluster "bench-driver-bisect-${mid}" "${probe_out}" \
        --base-url "http://agent-gateway.bench-substrate.svc.cluster.local:8080" \
        --ate-token-file "/var/run/bench-ate/token" \
        "${PROBE_ARGS[@]}"
    else
      bench_start_port_forward "bench-substrate" "agent-gateway" 18080 8080
      "${VENV_PY}" "${BENCH_DIR}/driver/bench_runner.py" \
        --base-url http://127.0.0.1:18080 \
        --ate-token-file "${ATE_TOKEN_FILE}" \
        "${PROBE_ARGS[@]}" \
        --output-dir "${probe_out}"
      bench_stop_port_forward
    fi

    probe_status="$(
      "${VENV_PY}" - "${probe_out}/step_summaries.json" <<'PY'
import json
import sys
rows = json.loads(open(sys.argv[1], encoding="utf-8").read())
if not rows:
    print("INVALID")
    raise SystemExit(0)
r = rows[0]
total = max(1, int(r.get("turns_total", 0)))
transport_err = int(r.get("turns_err_transport", 0))
backend_err = max(0, int(r.get("turns_err_infra", 0)) - transport_err)
# Treat >5% local transport drops (http_status=0) with <5% backend errors as a
# port-forward collapse rather than a Substrate capacity failure.
if (transport_err / total) > 0.05 and (backend_err / total) < 0.05:
    print(f"TRANSPORT_DROP:{transport_err}/{total}")
elif r.get("slo_passed"):
    print("PASS")
else:
    print("FAIL")
PY
    )"

    if [[ "${probe_status}" == TRANSPORT_DROP:* ]]; then
      echo "WARNING: Probe N=${mid} attempt ${attempt}/2 hit local port-forward collapse (${probe_status})." >&2
      if ((attempt == 1)); then
        echo "Retrying N=${mid} with a fresh agent-gateway port-forward..." >&2
        continue
      fi
      echo "ERROR: Probe N=${mid} failed due to local transport collapse twice; aborting without corrupting bisect state." >&2
      exit 1
    fi

    probe_valid="true"
    [[ "${probe_status}" == "PASS" ]] && passed="true"
    break
  done
  [[ "${probe_valid}" == "true" ]] || exit 1

  # Merge probe into RUN_ID Arm B & regenerate reports after every probe
  "${VENV_PY}" - "${RUN_ROOT}" "${probe_out}" <<'PY'
import json
import sys
from pathlib import Path

run_root = Path(sys.argv[1])
probe_out = Path(sys.argv[2])
arm_b_path = run_root / "arm-b-substrate" / "step_summaries.json"
probe_path = probe_out / "step_summaries.json"

merged = {}
for p in (arm_b_path, probe_path):
    if p.exists():
        for row in json.loads(p.read_text(encoding="utf-8")):
            merged[int(row["step_n"])] = row

ordered = [merged[k] for k in sorted(merged)]
arm_b_path.parent.mkdir(parents=True, exist_ok=True)
arm_b_path.write_text(json.dumps(ordered, indent=2), encoding="utf-8")
print(f"Merged Arm B steps: {[r['step_n'] for r in ordered]}")
PY

  RUN_INPUTS=()
  [[ -f "${RUN_ROOT}/arm-a1-k8s-always-on/step_summaries.json" ]] && RUN_INPUTS+=("${RUN_ROOT}/arm-a1-k8s-always-on/step_summaries.json")
  [[ -f "${RUN_ROOT}/arm-a2-k8s-scale-to-zero/step_summaries.json" ]] && RUN_INPUTS+=("${RUN_ROOT}/arm-a2-k8s-scale-to-zero/step_summaries.json")
  [[ -f "${RUN_ROOT}/arm-b-substrate/step_summaries.json" ]] && RUN_INPUTS+=("${RUN_ROOT}/arm-b-substrate/step_summaries.json")
  "${VENV_PY}" "${BENCH_DIR}/driver/generate_report.py" \
    --inputs "${RUN_INPUTS[@]}" \
    --out-md "${RUN_ROOT}/comparison_report.md" \
    --out-html "${RUN_ROOT}/comparison_dashboard.html"

  if [[ "${RUNC_ROOT}" != "${RUN_ROOT}" && -f "${RUNC_ROOT}/arm-a1-k8s-always-on/step_summaries.json" ]]; then
    RUNC_INPUTS=("${RUNC_ROOT}/arm-a1-k8s-always-on/step_summaries.json")
    [[ -f "${RUNC_ROOT}/arm-a2-k8s-scale-to-zero/step_summaries.json" ]] && RUNC_INPUTS+=("${RUNC_ROOT}/arm-a2-k8s-scale-to-zero/step_summaries.json")
    [[ -f "${RUN_ROOT}/arm-b-substrate/step_summaries.json" ]] && RUNC_INPUTS+=("${RUN_ROOT}/arm-b-substrate/step_summaries.json")
    "${VENV_PY}" "${BENCH_DIR}/driver/generate_report.py" \
      --inputs "${RUNC_INPUTS[@]}" \
      --out-md "${RUNC_ROOT}/comparison_report.md" \
      --out-html "${RUNC_ROOT}/comparison_dashboard.html"
  fi

  if [[ "${passed}" == "true" ]]; then
    LO="${mid}"
    echo ">>> N=${mid} PASSED -> new bracket: PASS=${LO}, FAIL=${HI}"
  else
    HI="${mid}"
    echo ">>> N=${mid} FAILED -> new bracket: PASS=${LO}, FAIL=${HI}"
  fi
done

echo ""
echo "================================================================"
echo "EXACT BINARY SEARCH COMPLETE: Max PASS = ${LO}, First FAIL = ${HI}"
echo "Reports updated:"
echo "  ${RUN_ROOT}/comparison_report.md"
if [[ "${RUNC_ROOT}" != "${RUN_ROOT}" && -f "${RUNC_ROOT}/comparison_report.md" ]]; then
  echo "  ${RUNC_ROOT}/comparison_report.md"
fi
echo "================================================================"
