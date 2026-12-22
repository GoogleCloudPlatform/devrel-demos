# Benchmark Methodology: Standard Kubernetes Pods vs. Agent Substrate

This document specifies the exact experimental design, hardware controls, workload model, telemetry definitions, SLO breaking criteria, cost-breakeven equations, and known caveats behind the apples-to-apples comparison of Standard Kubernetes Pods and Agent Substrate on Google Kubernetes Engine (GKE).

---

## 1. Research Questions

1. **Session density frontier:** On identical fixed compute hardware (autoscaling disabled), how many concurrent interactive stateful AI agent sessions can each architecture sustain before breaching latency, error, or scheduling SLOs?
2. **Wake latency vs. state fidelity:** What is the real end-to-end infrastructure wake and routing overhead after an idle gap, and does in-memory session state (`RAM`) and durable workspace state (`/workspace`) survive?
3. **Resource & network efficiency:** How much node RAM, CPU, and VPC Pod IP address space does each architecture consume at peak passing concurrency?
4. **Total-cost crossover:** After amortizing Agent Substrate's fixed control plane (`ate-system` + PostgreSQL) and regional GCS checkpoint operations, at what fleet size does Agent Substrate become cheaper than Standard Kubernetes per 1,000 session-hours?

---

## 2. Fixed Hardware & Isolation Controls

All three arms execute sequentially on the **exact same isolated GKE worker node pool** so hardware differences cannot skew results:

| Parameter | Value | Enforcement Mechanism |
| :--- | :--- | :--- |
| **Cluster** | GKE (`us-central1-a`, Dataplane V2, Workload Identity) | Dedicated GKE cluster with Agent Substrate installed ([GKE install guide](https://docs.cloud.google.com/kubernetes-engine/ai-ml/install-overview-substrate)) |
| **Worker pool** | `3 × c3-standard-4` (`4 vCPU`, `16 GiB RAM` each; `41,231.8 MiB` total allocatable RAM) | `scripts/setup_bench_nodepool.sh`, `--no-enable-autoscaling` |
| **Node isolation** | Label `bench-pool=workers` + taint `ate.dev/sandboxClass=gvisor:NoSchedule` | Keeps `ate-system`, `agent-gateway`, and `bench-infra` off the 3 worker nodes while allowing `atelet` DaemonSet to schedule natively |
| **Cross-arm cleanup** | Prior arm's workloads are completely deleted and awaited before the next arm begins | `bench_cleanup_substrate_workerpool` and `bench_cleanup_k8s_sessions` in `scripts/lib/common.sh` |
| **Control plane / load driver isolation** | `bench-infra` (`bench-router`, a stateless K8s `/actors/<session>` HTTP router with an optional mock LLM endpoint) and `agent-gateway` run on separate non-benchmark cluster nodes; `bench_runner.py` runs off the worker pool via either `DRIVER_MODE=local` (`kubectl port-forward`) or `DRIVER_MODE=in-cluster` (a Kubernetes `Job` in `bench-infra`) | No load-generator or gateway CPU/RAM competes with the 3 worker nodes |

---

## 3. Three-Arm Parity Matrix

Every arm runs the **exact same Python Google ADK workspace agent** (`uvicorn` + `FastAPI` + `google-adk` + `google-genai` + `InMemorySessionService` + `/workspace` file tools) behind an identical `/actors/<session>/chat` HTTP contract:

| Dimension | Arm A1: Standard K8s Always-On | Arm A2: Standard K8s Scale-to-Zero | Arm B: Agent Substrate |
| :--- | :--- | :--- | :--- |
| **Isolation unit** | 1 Deployment + 1 Service + 1 Pod per session | 1 Deployment + 1 Service + 1 Pod per session (scaled `1 -> 0 -> 1` on idle) | 1 Actor per session multiplexed onto 3 gVisor Worker Pods |
| **Container runtime** | Standard Linux (`runc`, unsandboxed) | Standard Linux (`runc`, unsandboxed) | **gVisor** (`ateworker-gvisor`, user-space kernel sandbox) |
| **Per-agent CPU** | Request `200m`, Limit `1000m` (5× burst allowed) | Request `200m`, Limit `1000m` (5× burst allowed) | Hard cap `cpuMillicores: 200` (no burst) |
| **Per-agent memory** | Request `512Mi`, Limit `512Mi` | Request `512Mi`, Limit `512Mi` | `memoryBytes: 536870912` (`512 MiB`) |
| **Worker Pod sizing** | N/A | N/A | 3 Worker Pods (`requests: 3200m / 11Gi`, `limits: 3600m / 11Gi`, 1 per node) |
| **Durable workspace** | `1 GiB` RWO PersistentVolumeClaim (`/workspace`) | `1 GiB` RWO PersistentVolumeClaim (`/workspace`) | `durableDir` volume (`/workspace`) |
| **In-memory state** | Resident in Pod RAM | Lost on every scale-to-0 (`0%` RAM fidelity) | Checkpointed via `SNAPSHOT_FIDELITY_MEMORY` + Golden Snapshot |
| **Idle policy** | Never suspended | Scaled to `replicas=0` immediately after each turn | `IDLE_AFTER=3s` via bounded parallel `RunIdleSweeper` (`DURABILITY_MODE_ASYNCHRONOUS`) |
| **Gemini auth & egress** | Direct GKE Workload Identity ADC (`bench-k8s-sa`, public egress) | Direct GKE Workload Identity ADC (`bench-k8s-sa`, public egress) | Zero-credential sandbox; `atenet-egress` injects Actor JWT to `agent-gateway /genai/` (ADC outside sandbox) |

---

## 4. Workload Model & Two-Tier LLM Protocol

### Per-Session State & Turn Loop
- **Working set (`BENCH_ALLOC_MIB=64`):** On Turn 1 (never during `/readyz`, so Golden Snapshot clones do not share dirty pages), each agent allocates a non-zero `64 MiB` `bytearray` (`bytearray(b"\x5a") * 64 MiB`). Combined with Python, FastAPI, ADK, and `google-genai`, measured median resident RSS is **164–173 MiB per agent** across all arms.
- **Golden Snapshot pre-warming:** Both `server_before.py` and `server_after.py` eagerly initialize `adk_app.root_agent.canonical_model.api_client` (Pydantic schemas and `SSLContext`, without opening TCP sockets) at process startup before `/readyz` returns. Per-session `instance_id` (UUID) and `_working_set_buf` remain strictly lazy on Turn 1.
- **Tool-calling turn:** Each chat turn asks the agent to write session status into `/workspace`, triggering a real multi-step ADK tool loop (`generateContent` -> `functionCall: write_workspace_file` -> `functionResponse` -> final `generateContent`).
- **Duty cycles & phase-in:**
  - **10% duty cycle (default):** `HOLD_SEC=180s`, `IDLE_SEC=45s` (±20% uniform jitter), `PHASE_IN_SEC=45s` uniform staggered start.
  - **5% duty cycle:** `HOLD_SEC=240s`, `IDLE_SEC=90s` (±20% uniform jitter), `PHASE_IN_SEC=90s`.
  - **2% duty cycle (sparse interactive sweep):** `HOLD_SEC=600s`, `IDLE_SEC=240s` (±20% uniform jitter), `PHASE_IN_SEC=240s`, `IDLE_AFTER=500ms`.

### LLM Modes (`LLM_MODE=live` Default vs. `LLM_MODE=mock`)
- **Live Gemini (`LLM_MODE=live`, default, `tier2-flash-lite`):** All 3 arms call live **`gemini-3.5-flash-lite`** on `global` via GKE Workload Identity (`roles/aiplatform.user` bound to both `bench-k8s/bench-k8s-sa` and `bench-substrate/agent-gateway`). Any HTTP `429` / `RESOURCE_EXHAUSTED` (DSQ throttling) is counted separately in `turns_429_dsq` and excluded from infrastructure error rates.
- **Deterministic Mock (`LLM_MODE=mock`, `tier1-mock`):** Routes `:generateContent` to the optional mock endpoint on `bench-router` speaking the exact Gemini JSON wire format with log-normal latency (median `450 ms`, sigma `0.35`, clamped `[150, 1800] ms`) and `32 KiB` tool payloads. Useful for offline CI or ultra-high-QPS sweeps (`N=500+`) without external API variance.

---

## 5. Latency Decomposition, State Fidelity & Arm A2 Fairness

### Isolating Infrastructure Overhead
Each agent records `server_turn_ms` (wall-clock time inside `/chat`, including LLM round-trips and tool execution) and returns it in the JSON response. The driver computes:

```text
overhead_ms = max(0, client_ms - server_turn_ms)
```

For Arm A2 (`k8s-scale-to-zero`), `client_ms` includes `k8s_cold_start_ms`:
1. `kubectl scale deploy/agent-<sid> --replicas=1`
2. `kubectl rollout status deploy/agent-<sid> --timeout=60s` (Pod scheduling + RWO PVC reattach + container boot + `/readyz`)
3. **Service Endpoint propagation wait:** Polling `GET /actors/<sid>/readyz` through the Service every `200 ms` (up to `15 s`) until HTTP `200`. Including this wait eliminates artificial `502 Bad Gateway` errors from GKE Dataplane V2 eBPF endpoint sync lag while measuring the true end-to-end wake time a real user or activator experiences.

### State Fidelity Verification
On every post-idle turn (`turn_idx > 1`), the driver verifies two independent booleans:
- **`ram_preserved`:** `response.instance_id == previous_instance_id` AND `response.in_memory_turns > previous_in_memory_turns`.
- **`workspace_preserved`:** `len(response.workspace.files) > 0`.

---

## 6. SLO Breaking Criteria

A step (`N` registered sessions) is marked **FAILED** if any of the following thresholds are breached:
1. **Scheduling / stability:** `> 0.5%` of sessions fail to become Ready within `K8S_PROVISION_TIMEOUT_SEC` (`180 s`), `> 0.5%` Pods are `OOMKilled` / `Evicted`, or `> 0.5%` Substrate Actors enter `ACTOR_STATE_CRASHED`.
2. **Infrastructure error rate:** `> 1.0%` non-429 HTTP errors (`5xx`, `503`, `504`, or transport failures) out of `turns_total - turns_429_dsq`.
3. **Wake & routing latency:** Either overall `overhead_p95 > 2,000 ms` OR `post_idle_overhead_p95 > 2,000 ms`.

Step ladders are chosen to avoid step-size rounding artifacts, and `bench_runner.py` automatically runs bounded midpoint bisection (`--bisect` enabled by default, `--bisect-max-probes 2`, `--bisect-min-gap 15`) between the last passing step and first breaking step (scaling down excess K8s Pods cleanly on downward probes and sorting `step_summaries.json` in ascending order):
- Arm A1: `10, 25, 45, 48, 50` (pinpoints the exact 48-Pod / 16-per-node ceiling on `3 × c3-standard-4`).
- Arm A2: `10, 25, 50` (run with `--no-stop-on-break` so cold-start scaling across `10 -> 50` is captured).
- Arm B: `25, 50, 100, 150, 200, 300`.

---

## 7. Cost-Breakeven Model

`driver/generate_report.py` can optionally model total hourly infrastructure cost per 1,000 session-hours directly from the **observed passing worker-node density** (`sessions_per_node_k8s` vs. `sessions_per_node_ate`) and the **observed turn rate** (`turns_per_session_hr` computed from the peak passing Substrate step's `turns_total / step_n / elapsed_hr`).

Because cloud prices vary by region, machine family, storage tier, and discount commitment, no list prices are hardcoded in this repository. Look up current rates for your cluster in the [Google Cloud Pricing Calculator](https://cloud.google.com/products/calculator) and pass them via CLI flags (`--node-usd-hr`, `--substrate-infra-hr`, `--pvc-gib-month`, `--checkpoint-usd`):

- **Standard K8s Always-On:** `ceil(sessions / sessions_per_node_k8s) * node_usd_hr + sessions * (pvc_gib_per_session * pvc_gib_month / 730)`
- **Agent Substrate:** `ceil(sessions / sessions_per_node_ate) * node_usd_hr + substrate_infra_hr + sessions * observed_turns_hr * checkpoint_usd`
  - `substrate_infra_hr` represents the amortized fixed `ate-system` + PostgreSQL control-plane infrastructure (commonly modeled as ~3 worker-node equivalents, or sized from your Cloud SQL + control-plane pool).
  - `checkpoint_usd` represents the per-checkpoint Cloud Storage Class A write cost (e.g., 5 Class A writes per checkpoint on regional Standard storage).

---

## 8. Generated Reports & Artifacts

Each run of `./benchmark/scripts/run_all_arms.sh` writes raw turn telemetry (`turns.jsonl`), per-step telemetry (`step_summaries.json`), a Markdown report (`comparison_report.md`), and a standalone interactive HTML dashboard (`comparison_dashboard.html`) under `benchmark/results/<RUN_ID>/` (gitignored so point-in-time results do not go stale in source control).

To compare both standard `runc` and GKE Sandbox (`gVisor`) baselines against the same Agent Substrate run without running Arm B twice, pass `ONLY_K8S=true` and `ARM_B_SUMMARY_PATH=<path-to-arm-b-step_summaries.json>` on the second run.

---

## 9. Transparent Caveats & Threats to Validity

1. **Kernel-isolation & CPU burst parity:**
   - By default (`GKE_SANDBOX=false`), Arms A1/A2 run unsandboxed `runc` containers with `1 vCPU` burst limits (`5×` request), while Arm B runs full **gVisor** user-space kernel isolation with hard `200m` CPU caps (no burst) and default-deny L7/SNI egress. Pass `GKE_SANDBOX=true` to run Arms A1/A2 inside GKE Sandbox (`runtimeClassName: gvisor`) on a dedicated `--sandbox type=gvisor` node pool for gVisor-to-gVisor parity.
   - Note that a clean GKE Sandbox pool without the `atelet` DaemonSet has slightly more allocatable CPU per node than the shared `bench-workers` pool (which runs `atelet` on every node).
2. **CPU oversubscription in Standard K8s:**
   - Teams can set lower K8s CPU requests (e.g., `50m`) to pack more idle Pods per node than the `200m` CPU-request ceiling. However, resident RAM (`~170–200 MiB` RSS/Pod) cannot be oversubscribed without OOMKills, whereas Agent Substrate scales with *concurrently active* sessions rather than total registered sessions.
3. **Arm A2 RWO PVC vs. `emptyDir` + GCS sync:**
   - Arm A2 mounts `1 GiB` RWO PVCs to match Agent Substrate's POSIX `durableDir` semantics without application rewrites. A custom `emptyDir` + GCS-sync sidecar would avoid GKE Persistent Disk attach latency, but still loses `100%` of in-memory RAM state on every idle and requires custom sync logic.
4. **Tail-latency variance near the SLO knee:**
   - Single 10-minute p95 windows carry natural GKE/GCS tail variance (~`±100–150 ms`). `bisect_substrate_exact.sh` defaults to `MIN_GAP=5` and automatically retries probes if local `kubectl port-forward` transport drops (`turns_err_transport > 5%`) occur.
5. **Gateway production hardening:**
   - `gateway/main.go` includes in-memory `EnsureActor` caching, `60 s` TTL `podCertificate` caching, bounded parallel idle suspension with exponential backoff, and retryable `503 still resuming` tracking.
   - For production HA (`replicas >= 2` + PDB), route traffic with consistent-hash session affinity on `actorName` or externalize idle tracking (e.g., Memorystore/Redis) so one gateway replica never suspends an Actor while another replica is actively serving a turn, and verify Actor JWT signatures against `ate-idp-server` JWKS on `/genai/` and `/internal/drain`.
6. **Warm local-disk restore vs. cold GCS restore:**
   - Within `atelet`'s `--snapshot-detach-delay` (default `30m`), benchmark restores hit **local node disk** (`/var/lib/ate`). Cold cross-node restores from Cloud Storage (after 30+ minutes idle or Worker drains) add GCS download latency proportional to compressed snapshot size.
7. **Control-plane cost sensitivity & conservative GCS accounting:**
   - Pass `--substrate-infra-hr` to test sensitivity across different control-plane topologies (for example, a small zonal PostgreSQL setup vs. a production HA Cloud SQL + multi-replica control plane). Conversely, charging Cloud Storage Class A writes on *every* turn is conservative against Agent Substrate because `--snapshot-upload-delay=5m` coalesces rapid turn-by-turn checkpoints on local disk.
8. **In-cluster `Job` driver (`DRIVER_MODE=in-cluster`):**
   - To eliminate workstation `kubectl port-forward` jitter and SPDY resets at high concurrency, set `DRIVER_MODE=in-cluster`. `run_all_arms.sh` and `bisect_substrate_exact.sh` run `bench_runner.py` as a Kubernetes `Job` in `bench-infra` pinned off the benchmark worker pools, talking directly to `bench-router`, `agent-gateway`, and `api.ate-system.svc:443`.
