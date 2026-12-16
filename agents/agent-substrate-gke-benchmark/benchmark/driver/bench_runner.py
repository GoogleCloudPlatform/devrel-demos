#!/usr/bin/env python3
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

"""Apples-to-apples 3-arm step-ramp benchmark driver: Standard K8s vs. Agent Substrate.

Arms:
  - k8s-always-on     (Arm A1): 1 Deployment + Service (+ optional PVC) per session, always resident.
  - k8s-scale-to-zero (Arm A2): 1 Deployment per session scaled to 0 when idle and back to 1 on turn.
  - substrate         (Arm B) : Multiplexed Agent Substrate Actors via always-on agent-gateway.

Every arm drives the exact same ADK workspace agent (/chat) through an identical
/actors/<session>/chat HTTP interface, separating client total latency from
in-container server_turn_ms to isolate infrastructure wake + routing overhead.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import random
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
from cluster_metrics import ClusterSnapshot, collect_cluster_snapshot


@dataclass
class TurnRecord:
    arm: str
    step_n: int
    session_id: str
    turn_idx: int
    was_post_idle: bool
    http_status: int
    client_ms: float
    server_ms: float
    overhead_ms: float
    k8s_cold_start_ms: float
    rss_mib: float
    ram_preserved: bool | None
    workspace_preserved: bool | None
    is_dsq_429: bool = False
    error: str = ""


@dataclass
class StepSummary:
    arm: str
    tier: str
    step_n: int
    duty_cycle_target: float
    turns_total: int
    turns_ok: int
    turns_err_infra: int
    turns_429_dsq: int
    error_rate_pct: float
    client_p50_ms: float
    client_p95_ms: float
    client_p99_ms: float
    overhead_p50_ms: float
    overhead_p95_ms: float
    overhead_p99_ms: float
    post_idle_overhead_p50_ms: float
    post_idle_overhead_p95_ms: float
    post_idle_overhead_p99_ms: float
    median_agent_rss_mib: float
    ram_fidelity_pct: float | None
    workspace_fidelity_pct: float | None
    slo_passed: bool
    break_reasons: list[str] = field(default_factory=list)
    cluster: dict[str, Any] = field(default_factory=dict)
    gateway_stats: dict[str, Any] = field(default_factory=dict)
    elapsed_sec: float = 0.0
    turns_err_transport: int = 0


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(xs[int(k)], 2)
    return round(xs[f] + (xs[c] - xs[f]) * (k - f), 2)


def build_k8s_session_yaml(
    namespace: str,
    session_id: str,
    image: str,
    mem_limit: str,
    cpu_request: str,
    cpu_limit: str,
    use_pvc: bool,
    genai_proxy_url: str,
    project_id: str,
    genai_location: str,
    adk_model: str,
    bench_alloc_mib: int,
    worker_label_key: str = "bench-pool",
    worker_label_val: str = "workers",
    worker_taint_key: str = "ate.dev/sandboxClass",
    worker_taint_val: str = "gvisor",
    gke_sandbox: bool = False,
    replicas: int = 1,
) -> str:
    """Renders 1 Deployment + 1 Service (+ optional 1Gi RWO PVC) pinned to bench-workers
    (or bench-k8s-gvisor with runtimeClassName: gvisor when gke_sandbox=True)."""
    if gke_sandbox:
        worker_label_val = "k8s-gvisor"
        worker_taint_key = "sandbox.gke.io/runtime"
        worker_taint_val = "gvisor"
    runtime_class_line = "      runtimeClassName: gvisor\n" if gke_sandbox else ""
    name = f"agent-{session_id}"
    docs: list[str] = []
    if use_pvc:
        docs.append(
            f"""apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {name}-ws
  namespace: {namespace}
  labels:
    bench-session: {session_id}
spec:
  accessModes: ["ReadWriteOnce"]
  resources:
    requests:
      storage: 1Gi"""
        )

    vol_block = (
        f"""      volumes:
        - name: workspace
          persistentVolumeClaim:
            claimName: {name}-ws"""
        if use_pvc
        else """      volumes:
        - name: workspace
          emptyDir: {}"""
    )

    env_extra = ""
    if genai_proxy_url:
        env_extra = f"""            - name: GENAI_PROXY_BASE_URL
              value: "{genai_proxy_url}"\n"""

    docs.append(
        f"""apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
  namespace: {namespace}
  labels:
    app: bench-agent
    bench-session: {session_id}
spec:
  replicas: {replicas}
  selector:
    matchLabels:
      app: bench-agent
      bench-session: {session_id}
  template:
    metadata:
      labels:
        app: bench-agent
        bench-session: {session_id}
    spec:
      serviceAccountName: bench-k8s-sa
{runtime_class_line}      nodeSelector:
        {worker_label_key}: {worker_label_val}
      tolerations:
        - key: "{worker_taint_key}"
          operator: "Equal"
          value: "{worker_taint_val}"
          effect: "NoSchedule"
      containers:
        - name: agent
          image: {image}
          ports:
            - containerPort: 8080
          env:
            - name: PORT
              value: "8080"
            - name: WORKSPACE_DIR
              value: "/workspace"
            - name: MOCK_LLM
              value: "false"
            - name: ADK_MODEL
              value: "{adk_model}"
            - name: BENCH_ALLOC_MIB
              value: "{bench_alloc_mib}"
            - name: GOOGLE_GENAI_USE_ENTERPRISE
              value: "true"
            - name: GOOGLE_CLOUD_PROJECT
              value: "{project_id}"
            - name: GOOGLE_CLOUD_LOCATION
              value: "{genai_location}"
{env_extra}          resources:
            requests:
              cpu: "{cpu_request}"
              memory: "{mem_limit}"
            limits:
              cpu: "{cpu_limit}"
              memory: "{mem_limit}"
          readinessProbe:
            httpGet:
              path: /readyz
              port: 8080
            initialDelaySeconds: 1
            periodSeconds: 2
          volumeMounts:
            - name: workspace
              mountPath: /workspace
{vol_block}"""
    )

    docs.append(
        f"""apiVersion: v1
kind: Service
metadata:
  name: {name}
  namespace: {namespace}
  labels:
    bench-session: {session_id}
spec:
  selector:
    app: bench-agent
    bench-session: {session_id}
  ports:
    - port: 8080
      targetPort: 8080"""
    )
    return "\n---\n".join(docs) + "\n"


def ensure_k8s_sessions(
    namespace: str,
    existing_n: int,
    target_n: int,
    args: argparse.Namespace,
) -> tuple[list[int], int]:
    """Provisions sessions [existing_n+1 .. target_n] in batch and waits for Ready.

    For k8s-scale-to-zero, Deployments are created at replicas=0 and scaled 0->1
    on demand before each turn (including Turn 1 and retries), so provisioning
    does not block waiting for Ready Pods. For k8s-always-on, readiness polling
    runs even when target_n <= existing_n (downward bisection).

    Returns (sorted_ready_session_indices, pending_timeout_count).
    """
    is_scale_to_zero = args.arm == "k8s-scale-to-zero"
    if target_n > existing_n:
        manifests = []
        for idx in range(existing_n + 1, target_n + 1):
            sid = f"s{idx:04d}"
            manifests.append(
                build_k8s_session_yaml(
                    namespace=namespace,
                    session_id=sid,
                    image=args.k8s_agent_image,
                    mem_limit=args.actor_memory,
                    cpu_request=args.k8s_cpu_request,
                    cpu_limit=args.actor_cpu,
                    use_pvc=args.use_pvc,
                    genai_proxy_url=args.k8s_genai_proxy_url,
                    project_id=args.project_id,
                    genai_location=args.genai_location,
                    adk_model=args.adk_model,
                    bench_alloc_mib=args.bench_alloc_mib,
                    gke_sandbox=args.gke_sandbox,
                    replicas=0 if is_scale_to_zero else 1,
                )
            )
        batch_yaml = "\n---\n".join(manifests)
        proc = subprocess.run(
            ["kubectl", "apply", "-f", "-"],
            input=batch_yaml,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            print(
                f"[warn] kubectl apply stderr: {proc.stderr.strip()}", file=sys.stderr
            )

    if is_scale_to_zero:
        return list(range(1, target_n + 1)), 0

    # Poll readiness up to args.k8s_provision_timeout_sec and track exact Ready session IDs.
    deadline = time.monotonic() + args.k8s_provision_timeout_sec
    ready_indices: list[int] = []
    while time.monotonic() < deadline:
        p = subprocess.run(
            [
                "kubectl",
                "-n",
                namespace,
                "get",
                "deploy",
                "-l",
                "app=bench-agent",
                "-o",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if p.returncode == 0 and p.stdout.strip():
            try:
                items = json.loads(p.stdout).get("items", [])
            except json.JSONDecodeError:
                items = []
            cur_ready: list[int] = []
            for d in items:
                if (d.get("status", {}).get("readyReplicas") or 0) >= 1:
                    sid = (
                        d.get("metadata", {}).get("labels", {}).get("bench-session", "")
                    )
                    if sid.startswith("s") and sid[1:].isdigit():
                        idx_num = int(sid[1:])
                        if 1 <= idx_num <= target_n:
                            cur_ready.append(idx_num)
            ready_indices = sorted(cur_ready)
            if len(ready_indices) >= target_n:
                return ready_indices, 0
        time.sleep(3)
    return ready_indices, max(0, target_n - len(ready_indices))


async def k8s_scale_deployment(
    namespace: str,
    session_id: str,
    replicas: int,
    client: httpx.AsyncClient | None = None,
    base_url: str = "",
) -> float:
    """Scales a single K8s session Deployment and (if scaling to 1) waits for
    both Pod readiness AND Service Endpoint propagation via /readyz."""
    name = f"agent-{session_id}"
    t0 = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(
        "kubectl",
        "-n",
        namespace,
        "scale",
        f"deploy/{name}",
        f"--replicas={replicas}",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()
    if replicas == 0:
        return (time.perf_counter() - t0) * 1000.0

    # 1. Wait until Pod passes readinessProbe (up to 60s)
    wait_proc = await asyncio.create_subprocess_exec(
        "kubectl",
        "-n",
        namespace,
        "rollout",
        "status",
        f"deploy/{name}",
        "--timeout=60s",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    await wait_proc.communicate()
    if wait_proc.returncode != 0:
        return (time.perf_counter() - t0) * 1000.0

    # 2. Wait for kube-proxy / Dataplane V2 Service Endpoint sync so callers
    #    don't get artificial 502s right after rollout status returns; include
    #    this true end-to-end propagation delay in k8s_cold_start_ms.
    if client is not None and base_url:
        readyz_url = f"{base_url.rstrip('/')}/actors/{session_id}/readyz"
        ep_deadline = time.monotonic() + 15.0
        while time.monotonic() < ep_deadline:
            with contextlib.suppress(httpx.HTTPError):
                r = await client.get(readyz_url, timeout=2.0)
                if r.status_code == 200:
                    break
            await asyncio.sleep(0.2)

    return (time.perf_counter() - t0) * 1000.0


async def run_session_loop(
    client: httpx.AsyncClient,
    arm: str,
    step_n: int,
    session_idx: int,
    base_url: str,
    namespace: str,
    stop_at: float,
    phase_in_sec: float,
    idle_sec: float,
    jitter: float,
    burst_mode: bool,
    disable_k8s_scale: bool,
    records: list[TurnRecord],
) -> None:
    session_id = f"s{session_idx:04d}"
    rng = random.Random(step_n * 10000 + session_idx)

    # Uniform phase-in prevents artificial lockstep; burst mode wakes everyone in 5s.
    if burst_mode:
        await asyncio.sleep(rng.uniform(0.0, 5.0))
    elif phase_in_sec > 0:
        await asyncio.sleep(rng.uniform(0.0, phase_in_sec))

    expected_instance_id: str | None = None
    prev_turns = 0
    turn_idx = 0

    while time.monotonic() < stop_at:
        turn_idx += 1
        was_post_idle = turn_idx > 1
        cold_start_ms = 0.0

        # Arm A2: scale Deployment 0 -> 1 before every turn (including Turn 1 & retries)
        if arm == "k8s-scale-to-zero" and not disable_k8s_scale:
            cold_start_ms = await k8s_scale_deployment(
                namespace, session_id, 1, client=client, base_url=base_url
            )

        t0 = time.perf_counter()
        url = f"{base_url.rstrip('/')}/actors/{session_id}/chat"
        payload = {
            "user_id": f"u-{session_id}",
            "session_id": f"sess-{session_id}",
            "message": f"Turn {turn_idx} for {session_id}: write status to /workspace.",
        }

        http_status = 0
        server_ms = 0.0
        rss_mib = 0.0
        ram_preserved: bool | None = None
        workspace_preserved: bool | None = None
        is_dsq_429 = False
        err_msg = ""

        try:
            is_local_pf = "127.0.0.1" in base_url or "localhost" in base_url
            resp = None
            for pf_attempt in range(4 if is_local_pf else 1):
                t0 = time.perf_counter()
                try:
                    resp = await client.post(url, json=payload)
                    break
                except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError):
                    # Cover transient 2-3s local kubectl port-forward reconnects;
                    # never retries HTTP 5xx/503/504 responses from the cluster.
                    if not is_local_pf or pf_attempt == 3:
                        raise
                    await asyncio.sleep(2.0)
            assert resp is not None
            http_status = resp.status_code
            client_ms = (time.perf_counter() - t0) * 1000.0 + cold_start_ms
            if http_status == 200:
                try:
                    body = resp.json()
                    server_ms = float(body.get("server_turn_ms", 0.0))
                    rss_mib = float(body.get("rss_mib", 0.0))
                    inst = body.get("instance_id") or body.get("boot_id")
                    turns = int(body.get("in_memory_turns", 0))
                    ws_before = (
                        body.get("workspace_before", {}).get("files", [])
                        if "workspace_before" in body
                        else body.get("workspace", {}).get("files", [])
                    )
                    if was_post_idle and expected_instance_id is not None:
                        ram_preserved = (inst == expected_instance_id) and (
                            turns > prev_turns
                        )
                        workspace_preserved = len(ws_before) > 0
                    expected_instance_id = inst
                    prev_turns = turns
                except (json.JSONDecodeError, ValueError) as exc:
                    http_status = 500
                    err_msg = f"JSONDecodeError: Malformed 200 response: {exc}"
            elif http_status == 429:
                is_dsq_429 = True
                err_msg = f"HTTP {http_status}: DSQ throttled"
            else:
                err_msg = f"HTTP {http_status}: {resp.text[:200]}"
        except Exception as exc:  # noqa: BLE001
            client_ms = (time.perf_counter() - t0) * 1000.0 + cold_start_ms
            err_msg = f"{type(exc).__name__}: {exc}"

        overhead_ms = max(0.0, client_ms - server_ms)
        records.append(
            TurnRecord(
                arm=arm,
                step_n=step_n,
                session_id=session_id,
                turn_idx=turn_idx,
                was_post_idle=was_post_idle,
                http_status=http_status,
                client_ms=round(client_ms, 2),
                server_ms=round(server_ms, 2),
                overhead_ms=round(overhead_ms, 2),
                k8s_cold_start_ms=round(cold_start_ms, 2),
                rss_mib=round(rss_mib, 2),
                ram_preserved=ram_preserved,
                workspace_preserved=workspace_preserved,
                is_dsq_429=is_dsq_429,
                error=err_msg,
            )
        )

        # Arm A2: scale idle Deployment to 0 during think gap
        if (
            arm == "k8s-scale-to-zero"
            and not disable_k8s_scale
            and time.monotonic() < stop_at
        ):
            await k8s_scale_deployment(namespace, session_id, 0)

        gap = idle_sec * rng.uniform(max(0.1, 1.0 - jitter), 1.0 + jitter)
        remaining = stop_at - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(gap, remaining))


def evaluate_step(
    arm: str,
    tier: str,
    step_n: int,
    duty_cycle: float,
    records: list[TurnRecord],
    cluster: ClusterSnapshot,
    gateway_stats: dict[str, Any],
    elapsed_sec: float,
    k8s_pending_timeouts: int,
    max_error_pct: float,
    max_overhead_p95_ms: float,
) -> StepSummary:
    ok = [r for r in records if r.http_status == 200]
    dsq_429 = [r for r in records if r.is_dsq_429]
    infra_err = [r for r in records if r.http_status != 200 and not r.is_dsq_429]
    transport_err = [r for r in infra_err if r.http_status == 0]
    denom = max(1, len(records) - len(dsq_429))
    err_pct = round(100.0 * len(infra_err) / denom, 2)

    client_vals = [r.client_ms for r in ok]
    overhead_vals = [r.overhead_ms for r in ok]
    post_idle_overheads = [r.overhead_ms for r in ok if r.was_post_idle]
    rss_vals = [r.rss_mib for r in ok if r.rss_mib > 0]

    ram_checks = [r.ram_preserved for r in ok if r.ram_preserved is not None]
    ws_checks = [r.workspace_preserved for r in ok if r.workspace_preserved is not None]
    ram_fid: float | None = (
        round(100.0 * sum(1 for x in ram_checks if x) / len(ram_checks), 1)
        if ram_checks
        else None
    )
    ws_fid: float | None = (
        round(100.0 * sum(1 for x in ws_checks if x) / len(ws_checks), 1)
        if ws_checks
        else None
    )

    break_reasons: list[str] = []
    if not ok:
        break_reasons.append("No successful turns completed")
    if (
        k8s_pending_timeouts > 0
        and (100.0 * k8s_pending_timeouts / max(1, step_n)) > 0.5
    ):
        break_reasons.append(
            f"Pending Pods > 0.5% ({k8s_pending_timeouts}/{step_n} failed to schedule)"
        )
    if (
        cluster.namespace_pods_oom_or_evicted > 0
        and (100.0 * cluster.namespace_pods_oom_or_evicted / max(1, step_n)) > 0.5
    ):
        break_reasons.append(
            f"OOMKilled/Evicted Pods > 0.5% ({cluster.namespace_pods_oom_or_evicted})"
        )
    if (
        cluster.actors_crashed > 0
        and (100.0 * cluster.actors_crashed / max(1, step_n)) > 0.5
    ):
        break_reasons.append(
            f"Crashed Actors > 0.5% ({cluster.actors_crashed}/{step_n})"
        )
    if err_pct > max_error_pct:
        transport_note = (
            f", transport_err={len(transport_err)}" if transport_err else ""
        )
        break_reasons.append(
            f"Infra error rate {err_pct}% > {max_error_pct}% ({len(infra_err)}/{denom}{transport_note})"
        )
    ov_p95 = percentile(overhead_vals, 95)
    post_idle_ov_p95 = percentile(post_idle_overheads, 95)
    if ok and ov_p95 > max_overhead_p95_ms:
        break_reasons.append(f"Overhead p95 {ov_p95} ms > {max_overhead_p95_ms} ms")
    elif post_idle_overheads and post_idle_ov_p95 > max_overhead_p95_ms:
        break_reasons.append(
            f"Post-idle overhead p95 {post_idle_ov_p95} ms > {max_overhead_p95_ms} ms"
        )

    return StepSummary(
        arm=arm,
        tier=tier,
        step_n=step_n,
        duty_cycle_target=duty_cycle,
        turns_total=len(records),
        turns_ok=len(ok),
        turns_err_infra=len(infra_err),
        turns_429_dsq=len(dsq_429),
        error_rate_pct=err_pct,
        client_p50_ms=percentile(client_vals, 50),
        client_p95_ms=percentile(client_vals, 95),
        client_p99_ms=percentile(client_vals, 99),
        overhead_p50_ms=percentile(overhead_vals, 50),
        overhead_p95_ms=ov_p95,
        overhead_p99_ms=percentile(overhead_vals, 99),
        post_idle_overhead_p50_ms=percentile(post_idle_overheads, 50),
        post_idle_overhead_p95_ms=percentile(post_idle_overheads, 95),
        post_idle_overhead_p99_ms=percentile(post_idle_overheads, 99),
        median_agent_rss_mib=percentile(rss_vals, 50),
        ram_fidelity_pct=ram_fid,
        workspace_fidelity_pct=ws_fid,
        slo_passed=len(break_reasons) == 0,
        break_reasons=break_reasons,
        cluster=cluster.to_dict(),
        gateway_stats=gateway_stats,
        elapsed_sec=round(elapsed_sec, 1),
        turns_err_transport=len(transport_err),
    )


async def fetch_gateway_stats(
    client: httpx.AsyncClient, base_url: str
) -> dict[str, Any]:
    with contextlib.suppress(httpx.HTTPError, ValueError):
        r = await client.get(f"{base_url.rstrip('/')}/metrics/bench", timeout=5.0)
        if r.status_code == 200:
            return r.json()
    return {}


def scale_down_k8s_sessions(namespace: str, current_n: int, target_n: int) -> int:
    """Deletes excess K8s session Deployments/Services/PVCs when bisecting downward."""
    if target_n >= current_n:
        return current_n
    deploys = [f"deploy/agent-s{idx:04d}" for idx in range(target_n + 1, current_n + 1)]
    svcs = [f"svc/agent-s{idx:04d}" for idx in range(target_n + 1, current_n + 1)]
    pvcs = [f"pvc/agent-s{idx:04d}-ws" for idx in range(target_n + 1, current_n + 1)]
    subprocess.run(
        [
            "kubectl",
            "-n",
            namespace,
            "delete",
            "--ignore-not-found",
            "--wait=true",
            *deploys,
            *svcs,
            *pvcs,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return target_n


async def _run_single_step(
    client: httpx.AsyncClient,
    args: argparse.Namespace,
    step_n: int,
    provisioned_k8s_n: int,
    turns_path: Path,
    summaries: list[StepSummary],
    summaries_path: Path,
) -> tuple[StepSummary, int]:
    print(
        f"\n=== [{args.arm} | {args.tier}] Step N={step_n} sessions "
        f"(hold={args.hold_sec}s, idle={args.idle_sec}s, phase_in={args.phase_in_sec}s) ===",
        flush=True,
    )
    pending_timeouts = 0
    session_indices = list(range(1, step_n + 1))
    if (
        args.arm in ("k8s-always-on", "k8s-scale-to-zero")
        and not args.skip_k8s_provision
    ):
        if step_n < provisioned_k8s_n:
            print(
                f"  Scaling down excess K8s sessions {step_n + 1}..{provisioned_k8s_n} before midpoint probe...",
                flush=True,
            )
            provisioned_k8s_n = scale_down_k8s_sessions(
                args.namespace, provisioned_k8s_n, step_n
            )
        ready_indices, pending_timeouts = ensure_k8s_sessions(
            args.namespace, provisioned_k8s_n, step_n, args
        )
        provisioned_k8s_n = max(provisioned_k8s_n, step_n)
        session_indices = ready_indices if ready_indices else [1]
        print(
            f"  Provisioned K8s sessions: {len(ready_indices)}/{step_n} Ready (pending timeouts: {pending_timeouts})",
            flush=True,
        )

    max_attempts = 2 if getattr(args, "retry_on_transport_drop", True) else 1
    summary: StepSummary | None = None
    for attempt in range(1, max_attempts + 1):
        step_records: list[TurnRecord] = []
        t_start = time.monotonic()
        stop_at = t_start + args.hold_sec

        tasks = [
            asyncio.create_task(
                run_session_loop(
                    client=client,
                    arm=args.arm,
                    step_n=step_n,
                    session_idx=i,
                    base_url=args.base_url,
                    namespace=args.namespace,
                    stop_at=stop_at,
                    phase_in_sec=args.phase_in_sec,
                    idle_sec=args.idle_sec,
                    jitter=args.jitter,
                    burst_mode=args.burst_mode,
                    disable_k8s_scale=args.skip_k8s_provision,
                    records=step_records,
                )
            )
            for i in session_indices
        ]

        hold_snapshots: list[ClusterSnapshot] = []

        async def _heartbeat(
            records: list[TurnRecord],
            start_ts: float,
            snapshots: list[ClusterSnapshot],
        ) -> None:
            while True:
                await asyncio.sleep(60.0)
                done = len(records)
                ok_cnt = sum(1 for r in records if r.http_status == 200)
                err_cnt = sum(
                    1 for r in records if r.http_status != 200 and not r.is_dsq_429
                )
                now_el = min(args.hold_sec, time.monotonic() - start_ts)
                print(
                    f"  [N={step_n}] {now_el:.0f}s/{args.hold_sec:.0f}s elapsed | "
                    f"turns={done} ok={ok_cnt} err={err_cnt}",
                    flush=True,
                )
                if not args.skip_cluster_metrics:
                    snap = await asyncio.to_thread(
                        collect_cluster_snapshot,
                        namespace=args.namespace,
                        arm=args.arm,
                        worker_node_selector=args.worker_node_selector,
                        atespace=args.atespace,
                        ate_token_file=args.ate_token_file,
                    )
                    snapshots.append(snap)

        hb_task = asyncio.create_task(_heartbeat(step_records, t_start, hold_snapshots))
        try:
            await asyncio.gather(*tasks)
        finally:
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task
        elapsed = time.monotonic() - t_start

        if args.skip_cluster_metrics:
            cluster = ClusterSnapshot(worker_nodes=args.assumed_worker_nodes)
        else:
            cluster = collect_cluster_snapshot(
                namespace=args.namespace,
                arm=args.arm,
                worker_node_selector=args.worker_node_selector,
                atespace=args.atespace,
                ate_token_file=args.ate_token_file,
            )
            # Merge peak steady-state telemetry observed during the hold window
            # so post-drain snapshots (e.g. Arm A2 scaling back to 0) do not
            # underreport peak Pod IPs, running Pods/Actors, or RAM/CPU usage.
            for hs in hold_snapshots:
                cluster.used_ram_mib = max(cluster.used_ram_mib, hs.used_ram_mib)
                cluster.used_cpu_millicores = max(
                    cluster.used_cpu_millicores, hs.used_cpu_millicores
                )
                cluster.namespace_pods_running = max(
                    cluster.namespace_pods_running, hs.namespace_pods_running
                )
                cluster.vpc_pod_ips_used = max(
                    cluster.vpc_pod_ips_used, hs.vpc_pod_ips_used
                )
                cluster.actors_running = max(cluster.actors_running, hs.actors_running)
                cluster.actors_crashed = max(cluster.actors_crashed, hs.actors_crashed)
        gw_stats = await fetch_gateway_stats(client, args.base_url)

        summary = evaluate_step(
            arm=args.arm,
            tier=args.tier,
            step_n=step_n,
            duty_cycle=args.duty_cycle,
            records=step_records,
            cluster=cluster,
            gateway_stats=gw_stats,
            elapsed_sec=elapsed,
            k8s_pending_timeouts=pending_timeouts,
            max_error_pct=args.max_error_pct,
            max_overhead_p95_ms=args.max_overhead_p95_ms,
        )

        # If >5% of turns failed with local transport drops (http_status=0, e.g.
        # kubectl port-forward SPDY reset) while real backend errors stayed <5%,
        # retry once after a brief pause instead of aborting the ramp.
        total_turns = max(1, summary.turns_total)
        backend_err = max(0, summary.turns_err_infra - summary.turns_err_transport)
        if (
            attempt < max_attempts
            and (summary.turns_err_transport / total_turns) > 0.05
            and (backend_err / total_turns) < 0.05
        ):
            print(
                f"  WARNING: Step N={step_n} attempt {attempt}/{max_attempts} hit local transport "
                f"collapse (transport_err={summary.turns_err_transport}/{summary.turns_total}, "
                f"backend_err={backend_err}). Retrying once after 5s...",
                flush=True,
            )
            await asyncio.sleep(5.0)
            continue

        # Append raw turns immediately so partial runs are never lost
        with turns_path.open("a", encoding="utf-8") as fh:
            for rec in step_records:
                fh.write(json.dumps(asdict(rec)) + "\n")
        break

    assert summary is not None
    summaries.append(summary)
    summaries.sort(key=lambda s: s.step_n)
    summaries_path.write_text(
        json.dumps([asdict(s) for s in summaries], indent=2), encoding="utf-8"
    )

    status_tag = (
        "PASS" if summary.slo_passed else f"BROKE ({'; '.join(summary.break_reasons)})"
    )
    print(
        f"  Result: {status_tag} | turns={summary.turns_ok}/{summary.turns_total} "
        f"err={summary.error_rate_pct}% (429={summary.turns_429_dsq}) | "
        f"client_p95={summary.client_p95_ms}ms | overhead_p95={summary.overhead_p95_ms}ms "
        f"(post-idle p95={summary.post_idle_overhead_p95_ms}ms) | "
        f"RAM_fidelity={summary.ram_fidelity_pct}% | RSS={summary.median_agent_rss_mib}MiB",
        flush=True,
    )
    return summary, provisioned_k8s_n


async def run_benchmark(args: argparse.Namespace) -> list[StepSummary]:
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    turns_path = out_dir / "turns.jsonl"
    summaries_path = out_dir / "step_summaries.json"

    steps = [int(x.strip()) for x in args.steps.split(",") if x.strip()]
    summaries: list[StepSummary] = []
    provisioned_k8s_n = 0
    last_passing_n = 0
    first_breaking_n = 0

    limits = httpx.Limits(
        max_connections=max(256, max(steps) * 2), max_keepalive_connections=128
    )
    timeout = httpx.Timeout(connect=15.0, read=90.0, write=30.0, pool=30.0)

    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        for step_n in steps:
            summary, provisioned_k8s_n = await _run_single_step(
                client,
                args,
                step_n,
                provisioned_k8s_n,
                turns_path,
                summaries,
                summaries_path,
            )
            if summary.slo_passed:
                last_passing_n = step_n
            else:
                first_breaking_n = step_n
                if not args.no_stop_on_break:
                    print(
                        f"Stopping ramp at N={step_n} because breaking SLO was breached.",
                        flush=True,
                    )
                    break

        # Bounded midpoint bisection between last_passing_n and first_breaking_n
        if (
            args.bisect
            and not args.no_stop_on_break
            and last_passing_n > 0
            and first_breaking_n > last_passing_n
        ):
            lo, hi = last_passing_n, first_breaking_n
            probes = 0
            while probes < args.bisect_max_probes and (hi - lo) >= args.bisect_min_gap:
                mid = (lo + hi) // 2
                if mid <= lo or mid >= hi:
                    break
                probes += 1
                print(
                    f"\n>>> Bisect probe {probes}/{args.bisect_max_probes}: "
                    f"testing midpoint N={mid} (pass={lo}, break={hi})",
                    flush=True,
                )
                summary, provisioned_k8s_n = await _run_single_step(
                    client,
                    args,
                    mid,
                    provisioned_k8s_n,
                    turns_path,
                    summaries,
                    summaries_path,
                )
                if summary.slo_passed:
                    lo = mid
                else:
                    hi = mid

    if getattr(args, "emit_summary_stdout", False):
        print("===BENCH_STEP_SUMMARIES_JSON_BEGIN===", flush=True)
        print(json.dumps([asdict(s) for s in summaries], indent=2), flush=True)
        print("===BENCH_STEP_SUMMARIES_JSON_END===", flush=True)

    return summaries


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="K8s vs. Agent Substrate 3-arm step-ramp benchmark driver"
    )
    p.add_argument(
        "--arm",
        required=True,
        choices=["k8s-always-on", "k8s-scale-to-zero", "substrate"],
    )
    p.add_argument(
        "--tier", default="tier1-mock", choices=["tier1-mock", "tier2-flash-lite"]
    )
    p.add_argument(
        "--base-url",
        required=True,
        help="Gateway or k8s-bench-proxy base URL (e.g. http://127.0.0.1:18080)",
    )
    p.add_argument(
        "--steps",
        default="10,25,50,100,200,350,500",
        help="Comma-separated session counts",
    )
    p.add_argument(
        "--hold-sec",
        type=float,
        default=180.0,
        help="Duration to hold each step (seconds)",
    )
    p.add_argument(
        "--idle-sec",
        type=float,
        default=45.0,
        help="Mean idle think gap between turns (seconds)",
    )
    p.add_argument(
        "--duty-cycle",
        type=float,
        default=0.10,
        help="Target active fraction label (e.g. 0.10 or 0.05)",
    )
    p.add_argument(
        "--phase-in-sec",
        type=float,
        default=45.0,
        help="Uniform staggered start window (seconds)",
    )
    p.add_argument(
        "--jitter", type=float, default=0.20, help="Idle gap +/- jitter fraction"
    )
    p.add_argument(
        "--burst-mode",
        action="store_true",
        help="Wake all sessions within 5s (thundering-herd test)",
    )
    p.add_argument("--namespace", default="bench-substrate")
    p.add_argument("--atespace", default="bench-substrate")
    p.add_argument("--ate-token-file", default="")
    p.add_argument("--worker-node-selector", default="bench-pool=workers")
    p.add_argument("--assumed-worker-nodes", type=int, default=3)
    p.add_argument("--output-dir", required=True)
    p.add_argument("--max-error-pct", type=float, default=1.0)
    p.add_argument("--max-overhead-p95-ms", type=float, default=2000.0)
    p.add_argument("--no-stop-on-break", action="store_true")
    p.add_argument(
        "--bisect",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Automatically probe midpoints between last passing and first breaking step (default: enabled)",
    )
    p.add_argument(
        "--bisect-max-probes",
        type=int,
        default=2,
        help="Max midpoint bisection probes after hitting a breaking step (default: 2)",
    )
    p.add_argument(
        "--bisect-min-gap",
        type=int,
        default=15,
        help="Stop bisecting once (break - pass) < bisect-min-gap (default: 15)",
    )
    p.add_argument(
        "--skip-k8s-provision",
        action="store_true",
        help="Skip kubectl apply/scale (for local/mock testing)",
    )
    p.add_argument(
        "--skip-cluster-metrics",
        action="store_true",
        help="Skip kubectl/ate telemetry harvest",
    )
    # K8s Arm A1/A2 pod settings (must match Substrate ActorTemplate identically!)
    p.add_argument("--k8s-agent-image", default="")
    p.add_argument("--actor-memory", default="512Mi")
    p.add_argument("--actor-cpu", default="1")
    p.add_argument("--k8s-cpu-request", default="200m")
    p.add_argument("--use-pvc", action="store_true")
    p.add_argument(
        "--gke-sandbox",
        action="store_true",
        help="Run Arms A1/A2 Pods with runtimeClassName: gvisor on bench-pool=k8s-gvisor nodes",
    )
    p.add_argument(
        "--k8s-genai-proxy-url",
        default="http://bench-router.bench-infra.svc.cluster.local:8080",
    )
    p.add_argument("--project-id", default="example-project")
    p.add_argument("--genai-location", default="global")
    p.add_argument("--adk-model", default="gemini-3.5-flash-lite")
    p.add_argument("--bench-alloc-mib", type=int, default=64)
    p.add_argument("--k8s-provision-timeout-sec", type=int, default=180)
    p.add_argument(
        "--retry-on-transport-drop",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Retry a step once if >5%% of turns fail with local transport drops (http_status=0)",
    )
    p.add_argument(
        "--emit-summary-stdout",
        action="store_true",
        help="Emit delimited step_summaries.json to stdout on completion (used by in-cluster Job runner)",
    )
    return p.parse_args(argv)


def main() -> None:
    args = parse_args()
    asyncio.run(run_benchmark(args))


if __name__ == "__main__":
    main()
