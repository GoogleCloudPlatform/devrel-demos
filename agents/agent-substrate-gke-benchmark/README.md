# Agent Substrate GKE Benchmark

Reproducible 3-arm GKE benchmark running a stateful [Google ADK](https://google.github.io/adk-docs/) workspace agent to compare **1-Pod-per-session Standard Kubernetes** against **[Agent Substrate](https://ate.dev)** on identical fixed-size GKE hardware.

[Overview](#overview) • [Architecture](#architecture) • [Prerequisites](#prerequisites) • [Quick Start](#quick-start) • [Configuration](#configuration-reference) • [Local Tests](#local-tests) • [Cleanup](#cleanup)

## Overview

Stateful AI agents that run code, edit workspace files, and hold conversation memory spend most of their lifetime idle waiting on users or LLM responses. Running one dedicated Kubernetes Pod per session preserves memory and responsiveness, but hits node scheduling limits quickly. Scaling Pods to zero frees compute, but incurs multi-second cold starts and loses in-memory state.

This project provides an **apples-to-apples 3-arm GKE benchmark** (`agent/`, `gateway/`, `benchmark/`) running the same stateful Google ADK agent across identical fixed-size worker nodes to measure session density, post-idle wake latency, memory fidelity, VPC Pod IP consumption, and modeled fleet cost:

1. **Arm A1 (Standard K8s Always-On):** 1 Pod + 1 Service + `1 GiB` RWO PVC per session (supports default `runc` and **GKE Sandbox** `runtimeClassName: gvisor` via `GKE_SANDBOX=true`).
2. **Arm A2 (Standard K8s Scale-to-Zero):** Same Pod + `1 GiB` RWO PVC scaled `1 -> 0 -> 1` on idle, including `/readyz` Service Endpoint propagation.
3. **Arm B (Agent Substrate):** Same pre-warmed ADK container multiplexed across shared gVisor Worker Pods with idle suspension and memory-fidelity checkpoint/restore.

See [benchmark/METHODOLOGY.md](./benchmark/METHODOLOGY.md) for the experimental protocol, latency decomposition, SLO breaking criteria, cost-breakeven equations, and caveats.

## Architecture

```mermaid
flowchart LR
    Driver["Benchmark Driver<br/>(local or in-cluster Job)"]

    subgraph Pool["Fixed 3 x c3-standard-4 GKE Worker Pool (autoscaling OFF)"]
        direction TB
        A1["Arm A1: Standard K8s Always-On<br/>1 Pod + 1 Service + 1 GiB RWO PVC / session<br/>(runc or GKE Sandbox gVisor)"]
        A2["Arm A2: Standard K8s Scale-to-Zero<br/>1 -> 0 -> 1 Deployment + 1 GiB RWO PVC / session"]
        B["Arm B: Agent Substrate<br/>Shared gVisor WorkerPool + Golden Snapshot<br/>Pause/Resume Actors with RAM & file fidelity"]
    end

    Router["bench-router<br/>(HTTP proxy / optional mock LLM)"]
    Gateway["agent-gateway (Go)<br/>EnsureActor, idle SuspendActor, /genai ADC proxy"]
    Gemini["Gemini API<br/>(Gemini platform via Workload Identity)"]

    Driver --> Router --> A1
    Router --> A2
    Driver --> Gateway --> B
    A1 -. "live mode" .-> Gemini
    A2 -. "live mode" .-> Gemini
    Gateway -. "live mode" .-> Gemini
```

### Repository Layout

```text
agent-substrate-gke-benchmark/
├── agent/          # Stateful Python 3.13 Google ADK workspace agent (Standard K8s & Agent Substrate Dockerfiles)
├── gateway/        # Always-on Go gateway (EnsureActor cache, idle SuspendActor, /internal/drain, /genai ADC proxy)
└── benchmark/      # 3-arm step-ramp driver, in-cluster Job support, bench-router, report generator & METHODOLOGY.md
```

## Prerequisites

> [!IMPORTANT]
> This benchmark requires a **GKE Standard** cluster with [Agent Substrate](https://ate.dev) installed and Workload Identity Federation enabled. If you do not have one yet, follow the official [GKE Agent Substrate Installation Guide](https://docs.cloud.google.com/kubernetes-engine/ai-ml/install-overview-substrate) (powered by [ai-on-gke/substrate-gke](https://github.com/ai-on-gke/substrate-gke)) or the [Agent Substrate Operator Install Guide](https://github.com/agent-substrate/substrate/blob/main/docs/guides/operator-install.md).

- Local CLIs: `gcloud`, `kubectl`, [`kubectl-ate`](https://github.com/agent-substrate/substrate/blob/main/docs/reference/kubectl-ate.md) (matching your cluster's installed Agent Substrate release), `go`, `jq`, `envsubst`, and Python 3.13+ (`uv` or `venv`).
- An Artifact Registry Docker repository in your Google Cloud project.

## Quick Start

### 1. Configure Environment & Python Virtualenv

```bash
cp .env.example .env
# Edit .env with your PROJECT_ID, CLUSTER, ZONE, and optional KUBECONFIG
# (inline CLI environment variables always override .env)

python3 -m venv agent/.venv
agent/.venv/bin/pip install -e "agent[dev]"
```

### 2. Provision the Fixed Worker Pool & Run the Benchmark

`benchmark/scripts/run_all_arms.sh` defaults to live Gemini (`LLM_MODE=live`, `gemini-3.5-flash-lite` via GKE Workload Identity) and auto-detects your cluster's installed `ateworker-gvisor` image tag from `ds/atelet`:

```bash
# Provision the isolated, fixed-size 3 x c3-standard-4 worker pool (autoscaling OFF)
./benchmark/scripts/setup_bench_nodepool.sh

# Run all 3 arms and write Markdown + standalone HTML reports to benchmark/results/<RUN_ID>/
./benchmark/scripts/run_all_arms.sh
```

> [!TIP]
> - For high-concurrency sweeps (`300+` sessions), set `DRIVER_MODE=in-cluster` so `bench_runner.py` runs as a Kubernetes `Job` inside `bench-infra`. This eliminates `kubectl port-forward` SPDY resets and workstation network RTT.
> - Set `LLM_MODE=mock` for deterministic offline/CI sweeps using the in-cluster `bench-router` mock endpoint (zero Gemini API calls).
> - Set `GKE_SANDBOX=true` to compare against GKE Sandbox (`runtimeClassName: gvisor`) Pods for kernel-isolation parity.

Common override examples:

```bash
# High-concurrency sparse interactive sweep (in-cluster driver, 4-min idle, 2% duty)
DRIVER_MODE=in-cluster HOLD_SEC=600 IDLE_SEC=240 PHASE_IN_SEC=240 DUTY_CYCLE=0.02 IDLE_AFTER=500ms \
  ./benchmark/scripts/run_all_arms.sh

# Compare against GKE Sandbox (gVisor) Pods while reusing an existing Arm B summary
DRIVER_MODE=in-cluster GKE_SANDBOX=true ONLY_K8S=true SKIP_BUILD=true \
  ARM_B_SUMMARY_PATH=benchmark/results/<PREV_RUN_ID>/arm-b-substrate/step_summaries.json \
  ./benchmark/scripts/run_all_arms.sh
```

## Configuration Reference

All scripts load settings with precedence **inline CLI env vars > `.env` > defaults** (see [.env.example](./.env.example)).

### Cluster, Registry & Model

| Variable | Default | Description |
| :--- | :--- | :--- |
| `PROJECT_ID` | *(required)* | Google Cloud project hosting GKE, Artifact Registry, and Gemini API. |
| `CLUSTER` | `agent-substrate-cluster` | Target GKE cluster name. |
| `ZONE` | `us-central1-a` | GKE cluster and node-pool zone. |
| `KUBECONFIG` | *(default kubeconfig)* | Optional path to an isolated kubeconfig file. |
| `POOL_NAME` / `NODE_COUNT` / `MACHINE_TYPE` | `bench-workers` / `3` / `c3-standard-4` | Fixed-size worker node pool (autoscaling disabled). |
| `NODE_SERVICE_ACCOUNT` | *(auto-detected)* | Service account for `setup_bench_nodepool.sh` (auto-detects a custom SA from existing cluster pools, falling back to the project's default Compute Engine service account). |
| `AR_LOCATION` / `AR_REPO_NAME` | `us-central1` / `docker-repo` | Artifact Registry location and Docker repository name. |
| `ADK_MODEL` | `gemini-3.5-flash-lite` | Gemini model called by all three arms when `LLM_MODE=live`. |
| `GENAI_LOCATION` | `global` | Gemini API location (`global` or regional endpoint). |

### Execution Modes

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DRIVER_MODE` | `local` | `local` (workstation via `kubectl port-forward`) or `in-cluster` (runs `bench_runner.py` as a K8s `Job` in `bench-infra`). |
| `LLM_MODE` | `live` | `live` (real Gemini API via GKE Workload Identity) or `mock` (deterministic in-cluster `bench-router` mock endpoint). |
| `GKE_SANDBOX` | `false` | When `true`, runs Arms A1/A2 inside GKE Sandbox (`runtimeClassName: gvisor`) on a dedicated `bench-k8s-gvisor` pool. |
| `AUTO_SETUP_NODEPOOL` | `false` | When `true`, automatically runs `setup_bench_nodepool.sh` if the required benchmark node pool does not exist. |
| `SKIP_BUILD` | `false` | Skip Cloud Build and reuse already-pushed Artifact Registry images. |
| `ONLY_ARM_B` / `ONLY_K8S` | `false` / `false` | Run only Agent Substrate (Arm B) or only Standard K8s (Arms A1/A2). Pair `ONLY_K8S=true` with `ARM_B_SUMMARY_PATH` to reuse an existing Arm B summary. |
| `DELETE_NODEPOOL` | `false` | Passed to `cleanup_bench.sh` to delete the `bench-workers` GKE node pool. |

<details>
<summary><strong>Workload, Delays, Sizing &amp; SLO Gates (click to expand)</strong></summary>

| Variable | Default | Description |
| :--- | :--- | :--- |
| `HOLD_SEC` | `180` | Hold duration (seconds) per concurrency step. Use `600` for sparse 4-minute idle sweeps. |
| `IDLE_SEC` / `PHASE_IN_SEC` | `45` / `45` | Mean idle think gap between turns and uniform staggered start window (seconds). |
| `IDLE_JITTER` | `0.20` | Uniform ± jitter fraction applied to `IDLE_SEC`. |
| `DUTY_CYCLE` | `0.10` | Target active duty-cycle label recorded in reports (e.g. `0.10`, `0.02`). |
| `IDLE_AFTER` | `3s` | Agent Substrate gateway idle threshold before calling `SuspendActor` (e.g. `500ms`, `3s`). |
| `BENCH_ALLOC_MIB` | `64` | Per-session in-memory working set allocated on Turn 1 (MiB). |
| `ACTOR_MEMORY` / `ACTOR_MEMORY_BYTES` | `512Mi` / `536870912` | Per-agent memory limit enforced identically across K8s Pods and Substrate Actors. |
| `K8S_CPU_REQUEST` / `K8S_PROVISION_TIMEOUT_SEC` | `200m` / `180` | Per-Pod CPU request and Pod Ready wait timeout (seconds) for Arms A1/A2. |
| `STEPS_K8S` / `STEPS_A2` / `STEPS_SUBSTRATE` | `10,25,45,48,50` / `10,25,50` / `25,50,100,150,200,300` | Comma-separated session counts for each arm. |
| `MAX_ERROR_PCT` / `MAX_OVERHEAD_P95_MS` | `1.0` / `2000` | Infrastructure error rate (%) and p95 wake/routing overhead (ms) SLO breaking gates. |
| `BISECT_MAX_PROBES` / `BISECT_MIN_GAP` | `2` / `15` | Auto-bisect probe cap and minimum `(break - pass)` gap between last pass and first break. |
| `MOCK_LATENCY_MEDIAN_MS` / `MOCK_LATENCY_SIGMA` / `MOCK_WORKSPACE_BYTES_KB` | `450` / `0.35` / `32` | Log-normal latency distribution and tool payload size when `LLM_MODE=mock`. |

</details>

## Local Tests

Run the Go and Python unit and wire-compatibility test suites without touching a GKE cluster:

```bash
# Go gateway & bench-router tests
(cd gateway && go test -race -v ./...)
(cd benchmark/bench-router && go test -race -v ./...)

# Python ADK agent & benchmark kit tests (includes live google-adk <-> bench-router wire test)
(cd agent && .venv/bin/pytest -v)
(cd benchmark && ../agent/.venv/bin/pytest -v)
```

## Cleanup

> [!NOTE]
> Running `cleanup_bench.sh` removes all benchmark namespaces, Actors, and PVCs. Pass `DELETE_NODEPOOL=true` to also delete the `3 x c3-standard-4` worker pool so you stop paying for benchmark compute.

```bash
DELETE_NODEPOOL=true ./benchmark/scripts/cleanup_bench.sh
```

## Further Reading

- [Agent Substrate Documentation](https://ate.dev)
- [GKE Agent Substrate Installation Guide](https://docs.cloud.google.com/kubernetes-engine/ai-ml/install-overview-substrate)
- [Benchmark Methodology](./benchmark/METHODOLOGY.md)
