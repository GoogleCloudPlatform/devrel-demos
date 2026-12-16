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

# Shared helper library for the K8s vs. Agent Substrate benchmark scripts.
# Sourced by setup_bench_nodepool.sh, run_all_arms.sh, bisect_substrate_exact.sh,
# and cleanup_bench.sh.

# Safely loads KEY=VALUE pairs from a local .env file without executing shell code
# and without overwriting variables already set in the caller's environment
# (precedence: inline CLI env vars > .env > script defaults).
bench_load_env_file() {
  local lib_dir bench_root repo_root env_file
  lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  bench_root="$(cd "${lib_dir}/../.." && pwd)"
  repo_root="$(cd "${bench_root}/.." && pwd)"
  if [[ -n "${BENCH_ENV_FILE:-}" ]]; then
    env_file="${BENCH_ENV_FILE}"
  elif [[ -f "${repo_root}/.env" ]]; then
    env_file="${repo_root}/.env"
  else
    env_file="${bench_root}/.env"
  fi
  [[ -f "${env_file}" ]] || return 0

  local raw_line line key val
  while IFS= read -r raw_line || [[ -n "${raw_line}" ]]; do
    line="${raw_line#"${raw_line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "${line}" || "${line}" == \#* ]] && continue
    [[ "${line}" == export[[:space:]]* ]] && line="${line#export}" && line="${line#"${line%%[![:space:]]*}"}"
    [[ "${line}" != *=* ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    val="${val#"${val%%[![:space:]]*}"}"
    # Validate identifier name
    [[ "${key}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    # Strip matching surrounding single or double quotes
    if [[ "${#val}" -ge 2 && ((${val:0:1} == '"' && ${val: -1} == '"') || (${val:0:1} == "'" && ${val: -1} == "'")) ]]; then
      val="${val:1:${#val}-2}"
    fi
    # Never overwrite an explicitly exported / inline CLI variable
    if [[ -z "${!key+x}" ]]; then
      export "${key}=${val}"
    fi
  done <"${env_file}"
}

bench_init_defaults() {
  bench_load_env_file
  export PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID in .env or environment (see .env.example)}"
  export ZONE="${ZONE:-us-central1-a}"
  export CLUSTER="${CLUSTER:-agent-substrate-cluster}"
  export POOL_NAME="${POOL_NAME:-bench-workers}"
  export NODE_COUNT="${NODE_COUNT:-3}"
  export MACHINE_TYPE="${MACHINE_TYPE:-c3-standard-4}"

  export AR_LOCATION="${AR_LOCATION:-us-central1}"
  export AR_REPO_NAME="${AR_REPO_NAME:-docker-repo}"
  export AR_REPO="${AR_LOCATION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO_NAME}"
  export GENAI_LOCATION="${GENAI_LOCATION:-global}"
  export ADK_MODEL="${ADK_MODEL:-gemini-3.5-flash-lite}"

  export BENCH_ALLOC_MIB="${BENCH_ALLOC_MIB:-64}"
  export ACTOR_MEMORY="${ACTOR_MEMORY:-512Mi}"
  export ACTOR_MEMORY_BYTES="${ACTOR_MEMORY_BYTES:-536870912}"
  export K8S_CPU_REQUEST="${K8S_CPU_REQUEST:-200m}"
  export K8S_PROVISION_TIMEOUT_SEC="${K8S_PROVISION_TIMEOUT_SEC:-180}"
  export IDLE_AFTER="${IDLE_AFTER:-3s}"

  export MOCK_LATENCY_MEDIAN_MS="${MOCK_LATENCY_MEDIAN_MS:-450}"
  export MOCK_LATENCY_SIGMA="${MOCK_LATENCY_SIGMA:-0.35}"
  export MOCK_WORKSPACE_BYTES_KB="${MOCK_WORKSPACE_BYTES_KB:-32}"

  local gopath
  gopath="$(go env GOPATH)"
  export PATH="${PATH}:${gopath}/bin"
}

bench_init_project_number() {
  if [[ -z "${PROJECT_NUMBER:-}" ]]; then
    PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
    export PROJECT_NUMBER
  fi
}

bench_refresh_ate_token() {
  kubectl create token -n ate-system ate-client \
    --audience api.ate-system.svc \
    --duration=4h >"${ATE_TOKEN_FILE}"
  chmod 600 "${ATE_TOKEN_FILE}"
  ATE_TOKEN_MINTED_AT="$(date +%s)"
  export ATE_TOKEN_MINTED_AT
}

bench_ensure_fresh_ate_token() {
  local now age
  now="$(date +%s)"
  age=$((now - ${ATE_TOKEN_MINTED_AT:-0}))
  if [[ ! -s "${ATE_TOKEN_FILE:-}" || "${age}" -ge 2700 ]]; then
    bench_refresh_ate_token
  fi
}

bench_init_ate_token() {
  local token_prefix="${1:-bench}"
  ATE_TOKEN_FILE="$(mktemp "/tmp/${token_prefix}-ate.XXXXXX.token")"
  export ATE_TOKEN_FILE
  bench_refresh_ate_token
}

ate() {
  bench_ensure_fresh_ate_token
  kubectl ate --token-file "${ATE_TOKEN_FILE}" "$@"
}

bench_stop_port_forward() {
  if [[ -n "${PF_PID:-}" ]]; then
    kill -TERM "${PF_PID}" 2>/dev/null || true
    pkill -P "${PF_PID}" 2>/dev/null || true
    wait "${PF_PID}" 2>/dev/null || true
    unset PF_PID
  fi
}

bench_start_port_forward() {
  local namespace="$1"
  local svc="$2"
  local local_port="$3"
  local remote_port="${4:-8080}"
  bench_stop_port_forward
  # Auto-reconnecting supervisor loop so transient GKE port-forward drops
  # during 10-minute steps recover within ~1s instead of failing the step.
  # Backgrounding kubectl + wait ensures SIGTERM interrupts wait immediately.
  (
    child=""
    trap '[[ -n "${child}" ]] && kill "${child}" 2>/dev/null || true; exit 0' TERM INT
    while true; do
      kubectl -n "${namespace}" port-forward "svc/${svc}" "${local_port}:${remote_port}" >/dev/null 2>&1 &
      child=$!
      wait "${child}" 2>/dev/null || true
      child=""
      sleep 0.2 &
      child=$!
      wait "${child}" 2>/dev/null || true
      child=""
    done
  ) &
  PF_PID=$!
  local pf_ready="false" _
  for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:${local_port}/healthz" >/dev/null 2>&1; then
      pf_ready="true"
      break
    fi
    sleep 1
  done
  if [[ "${pf_ready}" != "true" ]]; then
    bench_stop_port_forward
    echo "ERROR: Timed out waiting for port-forward ${namespace}/svc/${svc} on 127.0.0.1:${local_port}/healthz." >&2
    exit 1
  fi
}

bench_cleanup_trap() {
  bench_stop_port_forward
  if [[ -n "${ATE_TOKEN_FILE:-}" ]]; then
    rm -f "${ATE_TOKEN_FILE}"
  fi
}

bench_verify_worker_nodes() {
  local lib_dir setup_script node_count worker_nodes foreign_pods gvisor_count
  lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  setup_script="$(cd "${lib_dir}/.." && pwd)/setup_bench_nodepool.sh"

  worker_nodes="$(kubectl get nodes -l bench-pool=workers -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
  node_count="$(printf '%s\n' "${worker_nodes}" | grep -c . || true)"
  if [[ "${node_count}" -lt 1 ]]; then
    if [[ "${AUTO_SETUP_NODEPOOL:-false}" == "true" ]]; then
      echo "No bench-pool=workers nodes found; AUTO_SETUP_NODEPOOL=true -> provisioning ${POOL_NAME}..."
      GKE_SANDBOX=false "${setup_script}"
      worker_nodes="$(kubectl get nodes -l bench-pool=workers -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
      node_count="$(printf '%s\n' "${worker_nodes}" | grep -c . || true)"
    else
      echo "ERROR: No nodes labeled bench-pool=workers found. Run ./scripts/setup_bench_nodepool.sh first (or set AUTO_SETUP_NODEPOOL=true)." >&2
      exit 1
    fi
  fi
  echo "Found ${node_count} fixed worker nodes labeled bench-pool=workers."

  if [[ "${GKE_SANDBOX:-false}" == "true" && "${ONLY_ARM_B:-false}" != "true" ]]; then
    gvisor_count="$(kubectl get nodes -l bench-pool=k8s-gvisor --no-headers 2>/dev/null | wc -l | tr -d ' ')"
    if [[ "${gvisor_count}" -lt 1 ]]; then
      if [[ "${AUTO_SETUP_NODEPOOL:-false}" == "true" ]]; then
        echo "No bench-pool=k8s-gvisor nodes found; AUTO_SETUP_NODEPOOL=true -> provisioning GKE Sandbox pool..."
        GKE_SANDBOX=true "${setup_script}"
      else
        echo "ERROR: GKE_SANDBOX=true requires nodes labeled bench-pool=k8s-gvisor. Run GKE_SANDBOX=true ./scripts/setup_bench_nodepool.sh first (or set AUTO_SETUP_NODEPOOL=true)." >&2
        exit 1
      fi
    fi
  fi

  # Fail fast if a foreign workload (e.g. a leftover demo WorkerPool) is
  # occupying the fixed benchmark worker pool.
  foreign_pods="$(kubectl get pods -A -o json \
    | jq -r --arg nodes "${worker_nodes}" '
        ($nodes | split("\n") | map(select(length > 0))) as $wn |
        .items[]
        | select(.spec.nodeName as $n | $wn | index($n))
        | select(.status.phase == "Running" or .status.phase == "Pending")
        | select(([.metadata.ownerReferences[]?.kind] | index("DaemonSet")) | not)
        | select(.metadata.namespace as $ns | ["kube-system","gmp-system","ate-system","bench-k8s","bench-substrate"] | index($ns) | not)
        | "\(.metadata.namespace)/\(.metadata.name) on \(.spec.nodeName)"
      ')"
  if [[ -n "${foreign_pods}" ]]; then
    echo "ERROR: Foreign Pods are occupying bench-pool=workers nodes:" >&2
    printf '  %s\n' "${foreign_pods}" >&2
    echo "Remove those workloads (e.g., kubectl -n <ns> delete workerpool ...) before benchmarking." >&2
    exit 1
  fi
}

bench_build_images() {
  local bench_dir="$1"
  local demo_dir="$2"
  gcloud builds submit "${bench_dir}/bench-router" \
    --project="${PROJECT_ID}" \
    --tag="${AR_REPO}/bench-router:v1"
  gcloud builds submit "${demo_dir}/agent" \
    --project="${PROJECT_ID}" \
    --config="${demo_dir}/agent/cloudbuild.before.yaml" \
    --substitutions="_IMAGE=${AR_REPO}/adk-workspace-before:bench-v1"
  gcloud builds submit "${demo_dir}/agent" \
    --project="${PROJECT_ID}" \
    --config="${demo_dir}/agent/cloudbuild.after.yaml" \
    --substitutions="_IMAGE=${AR_REPO}/adk-workspace-after:bench-v1"
  gcloud builds submit "${demo_dir}/gateway" \
    --project="${PROJECT_ID}" \
    --tag="${AR_REPO}/adk-substrate-gateway:bench-v1"
  if [[ "${DRIVER_MODE:-local}" == "in-cluster" ]]; then
    gcloud builds submit "${bench_dir}/driver" \
      --project="${PROJECT_ID}" \
      --tag="${AR_REPO}/bench-driver:v1"
  fi
}

bench_resolve_images() {
  BENCH_ROUTER_IMAGE="$(gcloud artifacts docker images describe "${AR_REPO}/bench-router:v1" --project="${PROJECT_ID}" --format='value(image_summary.fully_qualified_digest)')"
  AGENT_BEFORE_IMAGE="$(gcloud artifacts docker images describe "${AR_REPO}/adk-workspace-before:bench-v1" --project="${PROJECT_ID}" --format='value(image_summary.fully_qualified_digest)')"
  AGENT_AFTER_IMAGE="$(gcloud artifacts docker images describe "${AR_REPO}/adk-workspace-after:bench-v1" --project="${PROJECT_ID}" --format='value(image_summary.fully_qualified_digest)')"
  GATEWAY_IMAGE="$(gcloud artifacts docker images describe "${AR_REPO}/adk-substrate-gateway:bench-v1" --project="${PROJECT_ID}" --format='value(image_summary.fully_qualified_digest)')"
  export BENCH_ROUTER_IMAGE AGENT_BEFORE_IMAGE AGENT_AFTER_IMAGE GATEWAY_IMAGE
  if [[ "${DRIVER_MODE:-local}" == "in-cluster" ]]; then
    BENCH_DRIVER_IMAGE="$(gcloud artifacts docker images describe "${AR_REPO}/bench-driver:v1" --project="${PROJECT_ID}" --format='value(image_summary.fully_qualified_digest)')"
    export BENCH_DRIVER_IMAGE
  fi

  # Match ateworker-gvisor version strictly to the cluster's installed atelet DaemonSet
  # (stripping atelet's @sha256:... digest so we don't attach atelet's digest to ateworker-gvisor).
  if [[ -z "${ATEWORKER_GVISOR_IMAGE:-}" ]]; then
    local atelet_img atelet_tag existing_worker_img
    atelet_img="$(kubectl -n ate-system get ds atelet -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
    atelet_tag="${atelet_img%%@*}"
    existing_worker_img="$(kubectl get workerpools -A -o jsonpath='{.items[0].spec.workerImage}' 2>/dev/null || true)"
    if [[ "${atelet_tag}" == *"/atelet:"* ]]; then
      ATEWORKER_GVISOR_IMAGE="${atelet_tag/\/atelet:/\/ateworker-gvisor:}"
    elif [[ -n "${existing_worker_img}" && "${existing_worker_img}" != *"@sha256:"* ]]; then
      ATEWORKER_GVISOR_IMAGE="${existing_worker_img}"
    else
      ATEWORKER_GVISOR_IMAGE="ghcr.io/agent-substrate/substrate/ateworker-gvisor:v1.1.0"
    fi
    export ATEWORKER_GVISOR_IMAGE
  fi
  echo "Using ATEWORKER_GVISOR_IMAGE=${ATEWORKER_GVISOR_IMAGE}"
}

bench_deploy_infra() {
  local bench_dir="$1"
  envsubst <"${bench_dir}/manifests/00-bench-infra.yaml" | kubectl apply -f -
  kubectl -n bench-infra rollout status deploy/bench-router --timeout=180s
}

bench_cleanup_k8s_sessions() {
  kubectl -n bench-k8s delete deploy,svc,pvc -l bench-session --ignore-not-found --wait=true || true
  kubectl -n bench-k8s delete deploy,svc,pvc -l app=bench-agent --ignore-not-found --wait=true || true
}

bench_cleanup_substrate_workerpool() {
  kubectl -n bench-substrate delete workerpool bench-workers --ignore-not-found --wait=true || true
  kubectl -n bench-substrate wait --for=delete pod -l workload=bench-agent --timeout=120s 2>/dev/null || true
}

bench_delete_substrate_actors() {
  echo "Cleaning any leftover Actors in bench-substrate..."
  ate get actors -a bench-substrate 2>/dev/null \
    | awk 'NR>1 {print $2}' \
    | xargs -r -P 16 -I{} \
      kubectl ate --token-file "${ATE_TOKEN_FILE}" delete actor {} -a bench-substrate 2>/dev/null || true
}

bench_prepare_substrate_arm() {
  local bench_dir="$1"
  # Refresh token right before Substrate setup so long K8s arms never cause expiry.
  bench_refresh_ate_token
  envsubst <"${bench_dir}/manifests/01-substrate-workerpool.yaml" | kubectl apply -f -
  kubectl -n bench-substrate wait --for=condition=Ready pod -l workload=bench-agent --timeout=240s

  ate create atespace bench-substrate 2>/dev/null || true
  ate create access-policy -a bench-substrate -f - <<'EOF' 2>/dev/null || true
metadata:
  name: default
bindings:
  - role: editor
    members:
      - user:system:serviceaccount:bench-substrate:agent-gateway
EOF

  # Allowlist bench-substrate/agent-gateway on atenet-router if missing.
  local new_spiffe="spiffe://cluster.local/ns/bench-substrate/sa/agent-gateway"
  local router_json container_idx updated_args_json
  router_json="$(kubectl -n ate-system get deploy atenet-router -o json)"
  container_idx="$(printf '%s' "${router_json}" | jq -r '.spec.template.spec.containers | to_entries | map(select(.value.name == "atenet-router")) | .[0].key // 0')"
  if ! printf '%s' "${router_json}" \
    | jq -r --argjson idx "${container_idx}" '.spec.template.spec.containers[$idx].args[]?' \
    | grep -qF "${new_spiffe}"; then
    updated_args_json="$(printf '%s' "${router_json}" \
      | jq --argjson idx "${container_idx}" --arg id "${new_spiffe}" '
          (.spec.template.spec.containers[$idx].args // []) as $args
          | if ($args | any(startswith("--ingress-allowed-spiffe-ids="))) then
              $args | map(if startswith("--ingress-allowed-spiffe-ids=") then . + "," + $id else . end)
            elif ($args | index("--ingress-allowed-spiffe-ids")) != null then
              ($args | index("--ingress-allowed-spiffe-ids")) as $i
              | $args | .[$i + 1] = (.[$i + 1] + "," + $id)
            else
              $args + ["--ingress-allowed-spiffe-ids=" + $id]
            end
        ')"
    kubectl -n ate-system patch deploy atenet-router --type=json \
      -p "[{\"op\":\"add\",\"path\":\"/spec/template/spec/containers/${container_idx}/args\",\"value\":${updated_args_json}}]"
    kubectl -n ate-system rollout status deploy/atenet-router --timeout=180s
  fi

  bench_delete_substrate_actors
  ate delete actor-template bench-coder-v1 -a bench-substrate 2>/dev/null || true
  envsubst <"${bench_dir}/manifests/02-substrate-template.yaml" | ate create actor-template -f -

  echo "Waiting for Golden Snapshot on bench-coder-v1..."
  local golden_ready="false" tpl_json golden_tag golden_err _
  for _ in $(seq 1 36); do
    tpl_json="$(ate get actor-template bench-coder-v1 -a bench-substrate -o json 2>/dev/null || true)"
    if [[ -n "${tpl_json}" ]]; then
      golden_err="$(printf '%s' "${tpl_json}" | jq -r '.status.goldenSnapshotStatus.errorMessage // empty' 2>/dev/null || true)"
      if [[ -n "${golden_err}" ]]; then
        echo "ERROR: Golden Snapshot failed for bench-coder-v1: ${golden_err}" >&2
        exit 1
      fi
      golden_tag="$(printf '%s' "${tpl_json}" | jq -r '.status.goldenSnapshotStatus.goldenTag.name // empty' 2>/dev/null || true)"
      if [[ -n "${golden_tag}" ]]; then
        golden_ready="true"
        break
      fi
    fi
    sleep 5
  done
  if [[ "${golden_ready}" != "true" ]]; then
    echo "ERROR: Timed out waiting for Golden Snapshot on bench-coder-v1." >&2
    exit 1
  fi
}

bench_deploy_gateway() {
  local bench_dir="$1"
  local upstream_url="$2"
  local force_restart="${3:-false}"
  export GENAI_UPSTREAM_BASE_URL="${upstream_url}"
  envsubst <"${bench_dir}/manifests/03-substrate-gateway.yaml" | kubectl apply -f -
  if [[ "${force_restart}" == "true" ]]; then
    kubectl -n bench-substrate rollout restart deploy/agent-gateway
  fi
  kubectl -n bench-substrate rollout status deploy/agent-gateway --timeout=180s
  # Wait deterministically until exactly 1 Ready agent-gateway Pod exists and
  # 0 terminating Pods remain before port-forward binds to svc/agent-gateway.
  if [[ "${force_restart}" == "true" ]]; then
    local _ gw_state
    for _ in $(seq 1 30); do
      gw_state="$(kubectl -n bench-substrate get pods -l app=agent-gateway -o json \
        | jq -r '[(.items | length),
                  ([.items[] | select(.metadata.deletionTimestamp != null)] | length),
                  ([.items[] | select(.metadata.deletionTimestamp == null and ([.status.conditions[]? | select(.type=="Ready" and .status=="True")] | length > 0))] | length)] | @tsv')"
      if [[ "${gw_state}" == $'1\t0\t1' ]]; then
        break
      fi
      sleep 2
    done
  fi
}

bench_ensure_aiplatform_iam() {
  local need_wait="false"
  local pair ns sa member
  for pair in "$@"; do
    ns="${pair%%:*}"
    sa="${pair##*:}"
    member="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/${ns}/sa/${sa}"
    if ! gcloud projects get-iam-policy "${PROJECT_ID}" \
      --flatten="bindings[].members" \
      --filter="bindings.role:roles/aiplatform.user AND bindings.members:${member}" \
      --format="value(bindings.members)" | grep -q "${member}"; then
      gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
        --member="${member}" \
        --role="roles/aiplatform.user" \
        --condition=None >/dev/null
      echo "Bound roles/aiplatform.user to ${ns}/${sa}."
      need_wait="true"
    else
      echo "IAM roles/aiplatform.user already bound for ${ns}/${sa}."
    fi
  done
  if [[ "${need_wait}" == "true" ]]; then
    echo "Waiting 70s for IAM propagation..."
    sleep 70
  fi
}

bench_ensure_tier2_iam() {
  bench_ensure_aiplatform_iam "bench-substrate:agent-gateway"
}

# Runs bench_runner.py inside the cluster (bench-infra namespace, pinned OFF
# benchmark worker pools) to eliminate workstation kubectl port-forward SPDY
# drops and network RTT, then extracts step_summaries.json locally.
bench_run_driver_in_cluster() {
  local job_name="$1"
  local out_dir="$2"
  shift 2
  mkdir -p "${out_dir}"

  # Refresh ATE token & sync into a short-lived Secret mounted by the Job Pod.
  bench_refresh_ate_token
  kubectl -n bench-infra create secret generic bench-ate-token \
    --from-file=token="${ATE_TOKEN_FILE}" \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null

  kubectl -n bench-infra delete job "${job_name}" --ignore-not-found --wait=true >/dev/null 2>&1 || true

  local args_json
  args_json="$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "$@" --emit-summary-stdout --output-dir /tmp/bench-out)"

  kubectl apply -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: ${job_name}
  namespace: bench-infra
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 3600
  template:
    spec:
      serviceAccountName: bench-driver
      restartPolicy: Never
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms:
              - matchExpressions:
                  - key: bench-pool
                    operator: DoesNotExist
      volumes:
        - name: ate-token
          secret:
            secretName: bench-ate-token
            defaultMode: 0400
      containers:
        - name: driver
          image: ${BENCH_DRIVER_IMAGE}
          args: ${args_json}
          volumeMounts:
            - name: ate-token
              mountPath: /var/run/bench-ate
              readOnly: true
          resources:
            requests:
              cpu: "500m"
              memory: "512Mi"
            limits:
              cpu: "2"
              memory: "1Gi"
EOF

  echo "Waiting for in-cluster driver Job bench-infra/${job_name} to start..."
  local _ pod_name=""
  for _ in $(seq 1 90); do
    pod_name="$(kubectl -n bench-infra get pods -l "job-name=${job_name}" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
    if [[ -n "${pod_name}" ]]; then
      local phase
      phase="$(kubectl -n bench-infra get pod "${pod_name}" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
      if [[ "${phase}" == "Running" || "${phase}" == "Succeeded" || "${phase}" == "Failed" ]]; then
        break
      fi
    fi
    sleep 2
  done
  if [[ -z "${pod_name}" ]]; then
    echo "ERROR: In-cluster driver Pod for job/${job_name} did not start." >&2
    exit 1
  fi

  local log_file="${out_dir}/driver.log"
  # Re-attach kubectl logs -f if GKE drops the idle HTTP/2 stream during long
  # silent hold windows (e.g. 600s), until the Pod actually terminates.
  local last_lines=0
  local first_attach=true
  while true; do
    if [[ "${first_attach}" == "true" ]]; then
      kubectl -n bench-infra logs -f "pod/${pod_name}" 2>/dev/null || true
      first_attach=false
    else
      kubectl -n bench-infra logs -f --tail=0 "pod/${pod_name}" 2>/dev/null || true
    fi
    local cur_phase
    cur_phase="$(kubectl -n bench-infra get pod "${pod_name}" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    if [[ "${cur_phase}" == "Succeeded" || "${cur_phase}" == "Failed" || -z "${cur_phase}" ]]; then
      break
    fi
    # Print any new lines emitted before re-attaching stream.
    local total_lines
    total_lines="$(kubectl -n bench-infra logs "pod/${pod_name}" 2>/dev/null | wc -l || echo 0)"
    if ((total_lines > last_lines)); then
      kubectl -n bench-infra logs "pod/${pod_name}" 2>/dev/null | tail -n "+$((last_lines + 1))" || true
      last_lines="${total_lines}"
    fi
    sleep 2
  done

  # Always fetch the complete Pod log once finished so step_summaries.json is intact.
  kubectl -n bench-infra logs "pod/${pod_name}" >"${log_file}"
  # Print the final summary lines (excluding the raw JSON block) for visibility.
  awk '
    /^===BENCH_STEP_SUMMARIES_JSON_BEGIN===$/ { skip=1; next }
    /^===BENCH_STEP_SUMMARIES_JSON_END===$/   { skip=0; next }
    !skip { print }
  ' "${log_file}"

  # Wait briefly for Job completion status & check exit code.
  local succeeded
  succeeded="$(kubectl -n bench-infra get job "${job_name}" -o jsonpath='{.status.succeeded}' 2>/dev/null || true)"
  if [[ "${succeeded}" != "1" ]]; then
    kubectl -n bench-infra wait --for=condition=complete "job/${job_name}" --timeout=60s >/dev/null 2>&1 || true
    succeeded="$(kubectl -n bench-infra get job "${job_name}" -o jsonpath='{.status.succeeded}' 2>/dev/null || true)"
  fi

  awk '
    /^===BENCH_STEP_SUMMARIES_JSON_BEGIN===$/ { cap=1; next }
    /^===BENCH_STEP_SUMMARIES_JSON_END===$/   { cap=0; next }
    cap { print }
  ' "${log_file}" >"${out_dir}/step_summaries.json"

  kubectl -n bench-infra delete secret bench-ate-token --ignore-not-found >/dev/null 2>&1 || true

  if [[ "${succeeded}" != "1" || ! -s "${out_dir}/step_summaries.json" ]]; then
    echo "ERROR: In-cluster driver job/${job_name} failed or produced no step_summaries.json (see ${log_file})." >&2
    exit 1
  fi
}
