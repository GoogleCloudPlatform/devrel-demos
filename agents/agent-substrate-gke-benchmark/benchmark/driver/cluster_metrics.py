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

"""Cluster telemetry collector for apples-to-apples K8s vs. Agent Substrate benchmarks.

Harvests node RAM/CPU usage, Pod counts/Pending/OOMKilled/Evicted, VPC Pod IPs,
and (on Substrate) Actor state counts and Worker capacity via kubectl / kubectl ate.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

CommandRunner = Callable[[list[str]], tuple[int, str, str]]


def default_runner(cmd: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def parse_k8s_memory_mib(raw: str) -> float:
    s = raw.strip()
    if not s or s.startswith("<"):
        return 0.0
    units = [
        ("Ki", 1.0 / 1024.0),
        ("Mi", 1.0),
        ("Gi", 1024.0),
        ("Ti", 1024.0 * 1024.0),
        ("K", 1000.0 / (1024.0 * 1024.0)),
        ("M", 1000.0 * 1000.0 / (1024.0 * 1024.0)),
        ("G", 1000.0**3 / (1024.0 * 1024.0)),
    ]
    try:
        for suffix, mult in units:
            if s.endswith(suffix):
                return float(s[: -len(suffix)]) * mult
        return float(s) / (1024.0 * 1024.0)
    except ValueError:
        return 0.0


def _safe_json_loads(raw: str, label: str, notes: list[str]) -> dict | list | None:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        notes.append(f"{label} invalid JSON: {exc.msg}")
        return None


@dataclass
class ClusterSnapshot:
    worker_nodes: int = 0
    allocatable_ram_mib: float = 0.0
    used_ram_mib: float = 0.0
    used_cpu_millicores: float = 0.0
    namespace_pods_total: int = 0
    namespace_pods_running: int = 0
    namespace_pods_pending: int = 0
    namespace_pods_oom_or_evicted: int = 0
    vpc_pod_ips_used: int = 0
    pvc_count: int = 0
    actors_total: int = 0
    actors_running: int = 0
    actors_suspended: int = 0
    actors_crashed: int = 0
    substrate_workers_active: int = 0
    substrate_workers_booked_actors: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def collect_cluster_snapshot(
    namespace: str,
    arm: str,
    worker_node_selector: str = "bench-pool=workers",
    atespace: str = "bench-substrate",
    ate_token_file: str = "",
    run: CommandRunner = default_runner,
) -> ClusterSnapshot:
    snap = ClusterSnapshot()

    # 1. Worker node capacity (fixed hardware pool)
    rc, out, _ = run(
        ["kubectl", "get", "nodes", "-l", worker_node_selector, "-o", "json"]
    )
    if rc == 0 and out.strip():
        data = _safe_json_loads(out, "kubectl get nodes", snap.notes)
        if isinstance(data, dict):
            items = data.get("items", [])
            snap.worker_nodes = len(items)
            for node in items:
                mem = node.get("status", {}).get("allocatable", {}).get("memory", "0")
                snap.allocatable_ram_mib += parse_k8s_memory_mib(mem)

    # 2. Live node RAM/CPU from metrics-server (kubectl top nodes)
    rc, out, _ = run(
        ["kubectl", "top", "nodes", "-l", worker_node_selector, "--no-headers"]
    )
    if rc == 0 and out.strip():
        for line in out.strip().splitlines():
            cols = line.split()
            if len(cols) >= 4:
                cpu_str, mem_str = cols[1], cols[3]
                if not cpu_str.startswith("<"):
                    with contextlib.suppress(ValueError):
                        if cpu_str.endswith("m"):
                            snap.used_cpu_millicores += float(cpu_str[:-1])
                        else:
                            snap.used_cpu_millicores += float(cpu_str) * 1000.0
                snap.used_ram_mib += parse_k8s_memory_mib(mem_str)

    # 3. Pods, Pending, OOMKilled/Evicted, and VPC Pod IPs in workload namespace
    rc, out, _ = run(["kubectl", "-n", namespace, "get", "pods", "-o", "json"])
    if rc == 0 and out.strip():
        parsed_pods = _safe_json_loads(out, "kubectl get pods", snap.notes)
        pods = parsed_pods.get("items", []) if isinstance(parsed_pods, dict) else []
        snap.namespace_pods_total = len(pods)
        ips: set[str] = set()
        runtimes: dict[str, int] = {}
        for p in pods:
            rc_name = p.get("spec", {}).get("runtimeClassName") or "default(runc)"
            runtimes[rc_name] = runtimes.get(rc_name, 0) + 1
            st = p.get("status", {})
            phase = st.get("phase", "")
            if phase == "Running":
                snap.namespace_pods_running += 1
            elif phase == "Pending":
                snap.namespace_pods_pending += 1
            if st.get("reason") == "Evicted":
                snap.namespace_pods_oom_or_evicted += 1
            pod_ip = st.get("podIP")
            if pod_ip:
                ips.add(pod_ip)
            for cs in st.get("containerStatuses", []):
                last_reason = (
                    cs.get("lastState", {}).get("terminated", {}).get("reason", "")
                )
                cur_reason = cs.get("state", {}).get("terminated", {}).get("reason", "")
                if "OOMKilled" in (last_reason, cur_reason):
                    snap.namespace_pods_oom_or_evicted += 1
        snap.vpc_pod_ips_used = len(ips)
        if runtimes:
            rt_summary = ", ".join(f"{k}={v}" for k, v in sorted(runtimes.items()))
            snap.notes.append(f"pod_runtimes: {rt_summary}")

    # 4. PVCs in workload namespace
    rc, out, _ = run(["kubectl", "-n", namespace, "get", "pvc", "-o", "json"])
    if rc == 0 and out.strip():
        parsed_pvc = _safe_json_loads(out, "kubectl get pvc", snap.notes)
        if isinstance(parsed_pvc, dict):
            snap.pvc_count = len(parsed_pvc.get("items", []))

    # 5. Agent Substrate Actor & Worker telemetry (Arm B)
    if arm == "substrate":
        # Auto-refresh ate_token_file if older than 45 minutes so multi-hour runs never expire.
        # Refresh the local token file if writable and older than 45 min.
        # In-cluster Jobs mount a read-only 4h Secret token, so skip refresh there.
        if (
            ate_token_file
            and run is default_runner
            and os.access(ate_token_file, os.W_OK)
        ):
            try:
                age_sec = time.time() - os.path.getmtime(ate_token_file)
            except OSError:
                age_sec = 999999.0
            if age_sec >= 2700.0:
                rc_tok, out_tok, _ = run(
                    [
                        "kubectl",
                        "create",
                        "token",
                        "-n",
                        "ate-system",
                        "ate-client",
                        "--audience",
                        "api.ate-system.svc",
                        "--duration=4h",
                    ]
                )
                if rc_tok == 0 and out_tok.strip():
                    with open(ate_token_file, "w", encoding="utf-8") as fh:
                        fh.write(out_tok)
                    os.chmod(ate_token_file, 0o600)

        ate_base = ["kubectl", "ate"]
        ate_endpoint = os.environ.get("ATE_ENDPOINT", "").strip()
        if not ate_endpoint and os.environ.get("KUBERNETES_SERVICE_HOST"):
            # Inside the cluster, talk directly to the ate-api-server Service
            # instead of falling back to kubectl port-forward.
            ate_endpoint = "api.ate-system.svc:443"
        if ate_endpoint:
            ate_base += ["--endpoint", ate_endpoint]
        if ate_token_file:
            ate_base += ["--token-file", ate_token_file]

        rc, out, err = run([*ate_base, "get", "actors", "-a", atespace, "-o", "json"])
        raw_actors = (
            _safe_json_loads(out, "kubectl-ate get actors", snap.notes)
            if rc == 0 and out.strip()
            else None
        )
        if raw_actors is not None:
            actors = (
                raw_actors
                if isinstance(raw_actors, list)
                else raw_actors.get("items", raw_actors.get("actors", []))
            )
            snap.actors_total = len(actors)
            for a in actors:
                state = a.get("status", {}).get("state", "")
                if state in ("ACTOR_STATE_RUNNING", "ACTOR_STATE_RESUMING"):
                    snap.actors_running += 1
                elif state in ("ACTOR_STATE_SUSPENDED", "ACTOR_STATE_SUSPENDING"):
                    snap.actors_suspended += 1
                elif state == "ACTOR_STATE_CRASHED":
                    snap.actors_crashed += 1
        else:
            # Fallback to table output if -o json format differs across CLI builds
            rc2, out2, err2 = run([*ate_base, "get", "actors", "-a", atespace])
            if rc2 == 0 and out2.strip():
                for line in out2.strip().splitlines()[1:]:
                    snap.actors_total += 1
                    if "ACTOR_STATE_RUNNING" in line or "ACTOR_STATE_RESUMING" in line:
                        snap.actors_running += 1
                    elif (
                        "ACTOR_STATE_SUSPENDED" in line
                        or "ACTOR_STATE_SUSPENDING" in line
                    ):
                        snap.actors_suspended += 1
                    elif "ACTOR_STATE_CRASHED" in line:
                        snap.actors_crashed += 1
            elif rc2 != 0:
                msg = (err2 or err or f"rc={rc2}").strip().splitlines()[0]
                snap.notes.append(f"kubectl-ate get actors failed: {msg}")
                print(
                    f"  WARNING: kubectl-ate get actors failed (rc={rc2}): {msg}",
                    file=sys.stderr,
                    flush=True,
                )

        rc, out, err = run([*ate_base, "get", "workers", "-n", namespace])
        if rc == 0 and out.strip():
            for line in out.strip().splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 4 and "ACTIVE" in cols[2]:
                    snap.substrate_workers_active += 1
                    if "/" in cols[3]:
                        with contextlib.suppress(ValueError):
                            snap.substrate_workers_booked_actors += int(
                                cols[3].split("/")[0]
                            )
        elif rc != 0:
            msg = (err or f"rc={rc}").strip().splitlines()[0]
            snap.notes.append(f"kubectl-ate get workers failed: {msg}")
            print(
                f"  WARNING: kubectl-ate get workers failed (rc={rc}): {msg}",
                file=sys.stderr,
                flush=True,
            )

    snap.allocatable_ram_mib = round(snap.allocatable_ram_mib, 1)
    snap.used_ram_mib = round(snap.used_ram_mib, 1)
    snap.used_cpu_millicores = round(snap.used_cpu_millicores, 1)
    return snap
