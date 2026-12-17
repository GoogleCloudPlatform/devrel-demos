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

"""Unit + live wire-compatibility tests for the K8s vs. Agent Substrate benchmark kit."""

from __future__ import annotations

import asyncio
import importlib
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

BENCH_ROOT = Path(__file__).resolve().parents[1]
DEMO_ROOT = BENCH_ROOT.parent
sys.path.insert(0, str(BENCH_ROOT / "driver"))
sys.path.insert(0, str(DEMO_ROOT / "agent"))

import bench_runner
import cluster_metrics
import generate_report


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_real_adk_and_google_genai_wire_compatibility_with_bench_router(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Spawns the compiled Go bench-router binary and executes a REAL google-adk + google-genai
    2-turn tool loop (functionCall -> write_workspace_file -> functionResponse -> final text)."""
    bin_path = tmp_path / "bench-router"
    build = subprocess.run(
        ["go", "build", "-o", str(bin_path), "."],
        cwd=str(BENCH_ROOT / "bench-router"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, f"go build failed: {build.stderr}"

    port = _free_port()
    proc = subprocess.Popen(
        [str(bin_path)],
        env={
            "LISTEN_ADDR": f"127.0.0.1:{port}",
            "MOCK_LATENCY_MEDIAN_MS": "25",
            "MOCK_LATENCY_SIGMA": "0",
            "MOCK_LATENCY_MIN_MS": "10",
            "MOCK_WORKSPACE_BYTES_KB": "8",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Wait for bench-router /healthz
        for _ in range(40):
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1.0)
                if r.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            pytest.fail("bench-router did not become healthy")

        workspace = tmp_path / "workspace"
        sysinfo = tmp_path / "sysinfo"
        workspace.mkdir()
        sysinfo.mkdir()
        (sysinfo / "actor-name").write_text("s0001\n", encoding="utf-8")
        (sysinfo / "atespace").write_text("bench-substrate\n", encoding="utf-8")
        (sysinfo / "actor-uid").write_text("uid-1\n", encoding="utf-8")

        monkeypatch.setenv("WORKSPACE_DIR", str(workspace))
        monkeypatch.setenv("ATE_SYSINFO_DIR", str(sysinfo))
        monkeypatch.setenv("MOCK_LLM", "false")
        monkeypatch.setenv("BENCH_ALLOC_MIB", "4")
        monkeypatch.setenv("ADK_MODEL", "gemini-3.5-flash-lite")
        monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", "true")
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "bench-proj")
        monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
        monkeypatch.setenv("GENAI_PROXY_BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

        import workspace_agent.agent as agent_mod
        import workspace_agent.server_after as after_mod

        importlib.reload(agent_mod)
        importlib.reload(after_mod)

        client = TestClient(after_mod.api)
        resp = client.post(
            "/chat",
            json={
                "user_id": "u1",
                "session_id": "s1",
                "message": "Write benchmark checkpoint",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["in_memory_turns"] == 1
        assert body["server_turn_ms"] > 0
        assert body["rss_mib"] > 0
        assert (
            "turn_2.txt" in body["workspace"]["files"]
            or len(body["workspace"]["files"]) >= 1
        )
        assert "verified workspace state" in body["reply"]

        # Verify bench-router observed BOTH the functionCall turn and the functionResponse turn
        m = httpx.get(f"http://127.0.0.1:{port}/metrics", timeout=2.0).json()
        assert m["tool_calls"] == 1
        assert m["text_responses"] == 1
        assert m["total_requests"] == 2
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_cluster_metrics_parsing_and_slo_evaluation():
    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if "get nodes" in joined:
            return (
                0,
                json.dumps(
                    {
                        "items": [
                            {"status": {"allocatable": {"memory": "13107200Ki"}}},
                            {"status": {"allocatable": {"memory": "13107200Ki"}}},
                            {"status": {"allocatable": {"memory": "13107200Ki"}}},
                        ]
                    }
                ),
                "",
            )
        if "top nodes" in joined:
            return (
                0,
                "n1 1200m 30% 6000Mi 46%\nn2 1000m 25% 5800Mi 45%\nn3 900m 22% 5500Mi 43%\n",
                "",
            )
        if "get pods" in joined:
            return (
                0,
                json.dumps(
                    {
                        "items": [
                            {"status": {"phase": "Running", "podIP": "10.0.0.1"}},
                            {"status": {"phase": "Running", "podIP": "10.0.0.2"}},
                            {"status": {"phase": "Running", "podIP": "10.0.0.3"}},
                        ]
                    }
                ),
                "",
            )
        if "get pvc" in joined:
            return 0, json.dumps({"items": []}), ""
        if "get actors" in joined and "-o json" in joined:
            return (
                0,
                json.dumps(
                    [
                        {"status": {"state": "ACTOR_STATE_RUNNING"}},
                        {"status": {"state": "ACTOR_STATE_SUSPENDED"}},
                        {"status": {"state": "ACTOR_STATE_SUSPENDED"}},
                    ]
                ),
                "",
            )
        if "get workers" in joined:
            return 0, "NAME POOL STATE ACTORS\nw1 p WORKER_STATE_ACTIVE 2/1000\n", ""
        return 1, "", "unknown"

    snap = cluster_metrics.collect_cluster_snapshot(
        namespace="bench-substrate", arm="substrate", run=fake_run
    )
    assert snap.worker_nodes == 3
    assert snap.used_ram_mib == 17300.0
    assert snap.vpc_pod_ips_used == 3
    assert snap.actors_total == 3
    assert snap.actors_suspended == 2
    assert snap.substrate_workers_booked_actors == 2

    # Verify DSQ 429s do NOT count as infra errors in SLO evaluation
    recs = [
        bench_runner.TurnRecord(
            "substrate",
            50,
            "s1",
            1,
            False,
            200,
            600.0,
            500.0,
            100.0,
            0.0,
            180.0,
            None,
            None,
        ),
        bench_runner.TurnRecord(
            "substrate",
            50,
            "s1",
            2,
            True,
            200,
            820.0,
            500.0,
            320.0,
            0.0,
            182.0,
            True,
            True,
        ),
        bench_runner.TurnRecord(
            "substrate",
            50,
            "s2",
            1,
            False,
            429,
            200.0,
            0.0,
            200.0,
            0.0,
            0.0,
            None,
            None,
            is_dsq_429=True,
        ),
    ]
    summary = bench_runner.evaluate_step(
        arm="substrate",
        tier="tier2-flash-lite",
        step_n=50,
        duty_cycle=0.10,
        records=recs,
        cluster=snap,
        gateway_stats={},
        elapsed_sec=60.0,
        k8s_pending_timeouts=0,
        max_error_pct=1.0,
        max_overhead_p95_ms=2000.0,
    )
    assert summary.slo_passed is True
    assert summary.turns_429_dsq == 1
    assert summary.error_rate_pct == 0.0
    assert summary.ram_fidelity_pct == 100.0


def test_report_generator_produces_markdown_html_and_breakeven(tmp_path: Path):
    k8s_file = tmp_path / "k8s.json"
    ate_file = tmp_path / "ate.json"
    k8s_file.write_text(
        json.dumps(
            [
                {
                    "arm": "k8s-always-on",
                    "tier": "tier1-mock",
                    "step_n": 60,
                    "duty_cycle_target": 0.1,
                    "turns_total": 120,
                    "turns_ok": 120,
                    "turns_err_infra": 0,
                    "turns_429_dsq": 0,
                    "error_rate_pct": 0.0,
                    "client_p50_ms": 510,
                    "client_p95_ms": 920,
                    "client_p99_ms": 1100,
                    "overhead_p50_ms": 12,
                    "overhead_p95_ms": 25,
                    "overhead_p99_ms": 40,
                    "post_idle_overhead_p50_ms": 11,
                    "post_idle_overhead_p95_ms": 24,
                    "post_idle_overhead_p99_ms": 38,
                    "median_agent_rss_mib": 210,
                    "ram_fidelity_pct": 100.0,
                    "workspace_fidelity_pct": 100.0,
                    "slo_passed": True,
                    "break_reasons": [],
                    "cluster": {
                        "worker_nodes": 3,
                        "used_ram_mib": 29000,
                        "namespace_pods_total": 60,
                        "vpc_pod_ips_used": 60,
                    },
                },
                {
                    "arm": "k8s-always-on",
                    "tier": "tier1-mock",
                    "step_n": 75,
                    "duty_cycle_target": 0.1,
                    "turns_total": 100,
                    "turns_ok": 100,
                    "turns_err_infra": 0,
                    "turns_429_dsq": 0,
                    "error_rate_pct": 0.0,
                    "client_p50_ms": 520,
                    "client_p95_ms": 940,
                    "client_p99_ms": 1200,
                    "overhead_p50_ms": 15,
                    "overhead_p95_ms": 30,
                    "overhead_p99_ms": 45,
                    "post_idle_overhead_p50_ms": 14,
                    "post_idle_overhead_p95_ms": 29,
                    "post_idle_overhead_p99_ms": 44,
                    "median_agent_rss_mib": 210,
                    "ram_fidelity_pct": 100.0,
                    "workspace_fidelity_pct": 100.0,
                    "slo_passed": False,
                    "break_reasons": ["Pending Pods > 0.5% (12/75 failed to schedule)"],
                    "cluster": {
                        "worker_nodes": 3,
                        "used_ram_mib": 34000,
                        "namespace_pods_total": 75,
                        "vpc_pod_ips_used": 63,
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    ate_file.write_text(
        json.dumps(
            [
                {
                    "arm": "substrate",
                    "tier": "tier1-mock",
                    "step_n": 360,
                    "duty_cycle_target": 0.1,
                    "turns_total": 720,
                    "turns_ok": 719,
                    "turns_err_infra": 1,
                    "turns_429_dsq": 0,
                    "error_rate_pct": 0.14,
                    "client_p50_ms": 880,
                    "client_p95_ms": 1350,
                    "client_p99_ms": 1620,
                    "overhead_p50_ms": 340,
                    "overhead_p95_ms": 520,
                    "overhead_p99_ms": 710,
                    "post_idle_overhead_p50_ms": 350,
                    "post_idle_overhead_p95_ms": 540,
                    "post_idle_overhead_p99_ms": 740,
                    "median_agent_rss_mib": 212,
                    "ram_fidelity_pct": 100.0,
                    "workspace_fidelity_pct": 100.0,
                    "slo_passed": True,
                    "break_reasons": [],
                    "cluster": {
                        "worker_nodes": 3,
                        "used_ram_mib": 19500,
                        "namespace_pods_total": 4,
                        "vpc_pod_ips_used": 4,
                        "actors_running": 34,
                        "actors_suspended": 326,
                        "actors_crashed": 0,
                    },
                },
            ]
        ),
        encoding="utf-8",
    )

    by_arm = generate_report.load_arm_runs([str(k8s_file), str(ate_file)])
    md_no_rates = generate_report.generate_markdown(by_arm, turns_per_session_hr=20.0)
    assert "Google Cloud Pricing Calculator" in md_no_rates

    md = generate_report.generate_markdown(
        by_arm,
        turns_per_session_hr=20.0,
        node_usd_hr=0.20,
        substrate_infra_hr=0.60,
        pvc_gib_month=0.10,
        checkpoint_usd=0.000025,
    )
    html_out = generate_report.generate_html_dashboard(
        by_arm, turns_per_session_hr=20.0
    )

    assert "k8s-always-on (tier1-mock)" in md
    assert "substrate (tier1-mock)" in md
    assert "Estimated breakeven fleet size" in md
    assert "<svg" in html_out
    be = generate_report.find_breakeven_fleet_size(
        20.0,
        120.0,
        20.0,
        node_usd_hr=0.20,
        substrate_infra_hr=0.60,
        pvc_gib_month=0.10,
        checkpoint_usd=0.000025,
    )
    assert be is not None and 50 <= be <= 150


def test_midpoint_bisection_enabled_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verifies run_benchmark automatically probes midpoints between last pass and first break."""
    visited: list[int] = []

    async def fake_run_single_step(
        client, args, step_n, provisioned_k8s_n, turns_path, summaries, summaries_path
    ):
        visited.append(step_n)
        passed = step_n <= 30
        s = bench_runner.StepSummary(
            arm=args.arm,
            tier=args.tier,
            step_n=step_n,
            duty_cycle_target=args.duty_cycle,
            turns_total=10,
            turns_ok=10 if passed else 0,
            turns_err_infra=0 if passed else 10,
            turns_429_dsq=0,
            error_rate_pct=0.0 if passed else 100.0,
            client_p50_ms=100.0,
            client_p95_ms=200.0,
            client_p99_ms=250.0,
            overhead_p50_ms=50.0,
            overhead_p95_ms=100.0,
            overhead_p99_ms=150.0,
            post_idle_overhead_p50_ms=50.0,
            post_idle_overhead_p95_ms=100.0,
            post_idle_overhead_p99_ms=150.0,
            median_agent_rss_mib=170.0,
            ram_fidelity_pct=100.0,
            workspace_fidelity_pct=100.0,
            slo_passed=passed,
            break_reasons=[] if passed else ["synthetic break"],
        )
        summaries.append(s)
        summaries.sort(key=lambda x: x.step_n)
        return s, step_n

    monkeypatch.setattr(bench_runner, "_run_single_step", fake_run_single_step)

    args = bench_runner.parse_args(
        [
            "--arm",
            "substrate",
            "--base-url",
            "http://127.0.0.1:18080",
            "--steps",
            "10,50,100",
            "--output-dir",
            str(tmp_path),
        ]
    )
    assert args.bisect is True
    summaries = asyncio.run(bench_runner.run_benchmark(args))
    # Ramp: 10 (pass) -> 50 (break, stop before 100); Bisect: 30 (pass) -> 40 (break)
    assert visited == [10, 50, 30, 40]
    assert [s.step_n for s in summaries] == [10, 30, 40, 50]


def test_transport_errors_tracked_separately_from_backend_5xx():
    """Verifies local client transport drops (http_status=0) are counted in
    turns_err_transport and surfaced in break_reasons."""
    snap = cluster_metrics.ClusterSnapshot(worker_nodes=3)
    recs = [
        bench_runner.TurnRecord(
            "substrate",
            310,
            "s1",
            1,
            False,
            200,
            600.0,
            500.0,
            100.0,
            0.0,
            175.0,
            None,
            None,
        ),
        bench_runner.TurnRecord(
            "substrate",
            310,
            "s2",
            1,
            False,
            0,
            50.0,
            0.0,
            50.0,
            0.0,
            0.0,
            None,
            None,
            error="ReadError:",
        ),
        bench_runner.TurnRecord(
            "substrate",
            310,
            "s3",
            1,
            False,
            503,
            120.0,
            0.0,
            120.0,
            0.0,
            0.0,
            None,
            None,
            error="HTTP 503",
        ),
    ]
    summary = bench_runner.evaluate_step(
        arm="substrate",
        tier="tier2-flash-lite",
        step_n=310,
        duty_cycle=0.02,
        records=recs,
        cluster=snap,
        gateway_stats={},
        elapsed_sec=60.0,
        k8s_pending_timeouts=0,
        max_error_pct=1.0,
        max_overhead_p95_ms=2000.0,
    )
    assert summary.slo_passed is False
    assert summary.turns_err_infra == 2
    assert summary.turns_err_transport == 1
    assert any("transport_err=1" in r for r in summary.break_reasons)


def test_zero_successful_turns_fails_slo_and_returns_none_fidelity():
    snap = cluster_metrics.ClusterSnapshot(worker_nodes=3)
    recs = [
        bench_runner.TurnRecord(
            "substrate",
            50,
            "s1",
            1,
            False,
            429,
            100.0,
            0.0,
            100.0,
            0.0,
            0.0,
            None,
            None,
            is_dsq_429=True,
        ),
    ]
    summary = bench_runner.evaluate_step(
        arm="substrate",
        tier="tier2-flash-lite",
        step_n=50,
        duty_cycle=0.02,
        records=recs,
        cluster=snap,
        gateway_stats={},
        elapsed_sec=60.0,
        k8s_pending_timeouts=0,
        max_error_pct=1.0,
        max_overhead_p95_ms=2000.0,
    )
    assert summary.slo_passed is False
    assert "No successful turns completed" in summary.break_reasons
    assert summary.ram_fidelity_pct is None
    assert summary.workspace_fidelity_pct is None


def test_cluster_metrics_handles_unknown_and_invalid_json():
    def bad_run(cmd: list[str]) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if "top nodes" in joined:
            return 0, "n1 <unknown> <unknown> <unknown> <unknown>\n", ""
        if "-o json" in joined:
            return 0, "{not valid json", ""
        return 1, "", "err"

    snap = cluster_metrics.collect_cluster_snapshot(
        namespace="bench-k8s", arm="k8s-always-on", run=bad_run
    )
    assert snap.used_cpu_millicores == 0.0
    assert snap.used_ram_mib == 0.0
    assert any("invalid JSON" in n for n in snap.notes)


def test_single_arm_report_skips_breakeven(tmp_path: Path):
    ate_file = tmp_path / "ate.json"
    ate_file.write_text(
        json.dumps(
            [
                {
                    "arm": "substrate",
                    "tier": "tier2-flash-lite",
                    "step_n": 100,
                    "duty_cycle_target": 0.02,
                    "turns_total": 200,
                    "turns_ok": 200,
                    "turns_err_infra": 0,
                    "turns_429_dsq": 0,
                    "error_rate_pct": 0.0,
                    "client_p50_ms": 1200,
                    "client_p95_ms": 2200,
                    "client_p99_ms": 2600,
                    "overhead_p50_ms": 400,
                    "overhead_p95_ms": 900,
                    "overhead_p99_ms": 1100,
                    "post_idle_overhead_p50_ms": 420,
                    "post_idle_overhead_p95_ms": 950,
                    "post_idle_overhead_p99_ms": 1150,
                    "median_agent_rss_mib": 175,
                    "ram_fidelity_pct": None,
                    "workspace_fidelity_pct": None,
                    "slo_passed": True,
                    "break_reasons": [],
                    "cluster": {
                        "worker_nodes": 3,
                        "used_ram_mib": 7000,
                        "namespace_pods_total": 4,
                        "vpc_pod_ips_used": 4,
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    by_arm = generate_report.load_arm_runs([str(ate_file)])
    md = generate_report.generate_markdown(by_arm)
    assert "Skipped: requires passing runs from both" in md
    assert "| n/a |" in md
