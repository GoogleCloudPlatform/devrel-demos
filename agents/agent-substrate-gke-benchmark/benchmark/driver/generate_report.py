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

"""Generates a publication-ready Markdown report + standalone HTML dashboard
comparing Standard K8s (Always-On & Scale-to-Zero) vs. Agent Substrate.

Includes breaking-point frontier, latency p50/p95/p99, RAM & Pod IP efficiency,
state fidelity, and total-cost crossover per 1,000 session-hours (amortizing
fixed ate-system control-plane overhead and regional Standard GCS checkpoints).
"""

from __future__ import annotations

import argparse
import html
import json
import math
from pathlib import Path
from typing import Any

# Cost modeling is opt-in via CLI flags (--node-usd-hr, --substrate-infra-hr,
# --pvc-gib-month, --checkpoint-usd) using current rates from the Google Cloud
# Pricing Calculator (https://cloud.google.com/products/calculator).


def load_arm_runs(paths: list[str]) -> dict[str, list[dict[str, Any]]]:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for p in paths:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        if not data:
            continue
        dc = float(data[0].get("duty_cycle_target", 0.10))
        dc_suffix = f", {round(dc * 100)}% duty" if abs(dc - 0.10) > 1e-6 else ""
        key = f"{data[0]['arm']} ({data[0]['tier']}{dc_suffix})"
        if key in by_arm:
            merged = {int(s["step_n"]): s for s in by_arm[key]}
            for s in data:
                merged[int(s["step_n"])] = s
            by_arm[key] = [merged[k] for k in sorted(merged)]
        else:
            by_arm[key] = data
    return by_arm


def max_passing_step(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    passing = [s for s in steps if s.get("slo_passed")]
    return max(passing, key=lambda s: s["step_n"]) if passing else None


def first_breaking_step(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    broken = [s for s in steps if not s.get("slo_passed")]
    return min(broken, key=lambda s: s["step_n"]) if broken else None


def estimate_cost_per_1k_session_hours(
    sessions: int,
    sessions_per_node_k8s: float,
    sessions_per_node_ate: float,
    turns_per_session_hr: float,
    node_usd_hr: float,
    substrate_infra_hr: float | None = None,
    pvc_gib_month: float = 0.0,
    checkpoint_usd: float = 0.0,
    pvc_gib_per_session: float = 1.0,
) -> tuple[float, float]:
    """Returns (k8s_always_on_usd_per_1k_sh, substrate_usd_per_1k_sh)."""
    if substrate_infra_hr is None:
        substrate_infra_hr = 3.0 * node_usd_hr
    k8s_nodes = max(1, math.ceil(sessions / max(1.0, sessions_per_node_k8s)))
    k8s_pvc_hr = sessions * pvc_gib_per_session * (pvc_gib_month / 730.0)
    k8s_total_hr = k8s_nodes * node_usd_hr + k8s_pvc_hr

    ate_nodes = max(1, math.ceil(sessions / max(1.0, sessions_per_node_ate)))
    ate_gcs_hr = sessions * turns_per_session_hr * checkpoint_usd
    ate_total_hr = ate_nodes * node_usd_hr + substrate_infra_hr + ate_gcs_hr

    scale = 1000.0 / max(1, sessions)
    return round(k8s_total_hr * scale, 2), round(ate_total_hr * scale, 2)


def find_breakeven_fleet_size(
    sessions_per_node_k8s: float,
    sessions_per_node_ate: float,
    turns_per_session_hr: float,
    node_usd_hr: float,
    substrate_infra_hr: float | None = None,
    pvc_gib_month: float = 0.0,
    checkpoint_usd: float = 0.0,
) -> int | None:
    for n in range(10, 50001, 5):
        k8s_c, ate_c = estimate_cost_per_1k_session_hours(
            n,
            sessions_per_node_k8s,
            sessions_per_node_ate,
            turns_per_session_hr,
            node_usd_hr=node_usd_hr,
            substrate_infra_hr=substrate_infra_hr,
            pvc_gib_month=pvc_gib_month,
            checkpoint_usd=checkpoint_usd,
        )
        if ate_c < k8s_c:
            return n
    return None


def generate_markdown(
    by_arm: dict[str, list[dict[str, Any]]],
    turns_per_session_hr: float | None = None,
    node_usd_hr: float | None = None,
    substrate_infra_hr: float | None = None,
    pvc_gib_month: float = 0.0,
    checkpoint_usd: float = 0.0,
) -> str:
    lines: list[str] = [
        "# Apples-to-Apples Benchmark Report: Standard Kubernetes vs. Agent Substrate",
        "",
        "## 1. Executive Summary (Breaking-Point Frontier)",
        "",
        "| Arm & Tier | Max Passing Sessions | First Breaking Step | Breaking Cause | Post-Idle Overhead p50 / p95 (ms) | RAM Fidelity | Pod IPs at Peak |",
        "| :--- | ---: | ---: | :--- | :---: | ---: | ---: |",
    ]

    k8s_density: float | None = None
    ate_density: float | None = None
    observed_turns_hr = (
        turns_per_session_hr if turns_per_session_hr is not None else 20.0
    )
    best_ate_density = 0.0

    for label, steps in by_arm.items():
        best = max_passing_step(steps)
        broke = first_breaking_step(steps)
        ref = best or steps[0]
        nodes = max(1, ref.get("cluster", {}).get("worker_nodes") or 3)
        max_n = best["step_n"] if best else 0
        if "k8s-always-on" in label and max_n > 0:
            k8s_density = max_n / nodes
        if (
            best is not None
            and "substrate" in label
            and max_n > 0
            and (max_n / nodes) >= best_ate_density
        ):
            best_ate_density = max_n / nodes
            ate_density = best_ate_density
            if turns_per_session_hr is None:
                elapsed_sec = float(best.get("elapsed_sec", 0.0) or 0.0)
                if elapsed_sec > 0 and best.get("turns_total", 0) > 0:
                    observed_turns_hr = round(
                        float(best["turns_total"])
                        / max(1, max_n)
                        / (elapsed_sec / 3600.0),
                        1,
                    )

        broke_str = str(broke["step_n"]) if broke else "Not reached"
        cause_str = (
            "; ".join(broke["break_reasons"]) if broke else "All tested steps passed"
        )
        ov = f"{ref['post_idle_overhead_p50_ms']:.1f} / {ref['post_idle_overhead_p95_ms']:.1f}"
        ips = ref.get("cluster", {}).get("vpc_pod_ips_used", 0)
        ram_fid = ref.get("ram_fidelity_pct")
        ram_fid_str = f"{ram_fid:.1f}%" if ram_fid is not None else "n/a"
        lines.append(
            f"| {label} | **{max_n}** ({max_n / nodes:.1f}/node) | {broke_str} | {cause_str} | {ov} | {ram_fid_str} | {ips} |"
        )

    lines += [
        "",
        "## 2. Step-by-Step Telemetry Breakdown",
        "",
    ]

    for label, steps in by_arm.items():
        lines += [
            f"### {label}",
            "",
            "| N Sessions | SLO | Turns OK / Total | Infra Err % | DSQ 429 | Client p50 / p95 (ms) | Overhead p50 / p95 (ms) | Post-Idle Overhead p95 (ms) | Agent RSS (MiB) | Node RAM Used (MiB) | Pods / IPs | Actors (Run/Susp/Crash) |",
            "| ---: | :---: | ---: | ---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: |",
        ]
        for s in steps:
            c = s.get("cluster", {})
            slo = "PASS" if s["slo_passed"] else "FAIL"
            actors_str = (
                f"{c.get('actors_running', 0)}/{c.get('actors_suspended', 0)}/{c.get('actors_crashed', 0)}"
                if s["arm"] == "substrate"
                else "n/a"
            )
            lines.append(
                f"| {s['step_n']} | {slo} | {s['turns_ok']}/{s['turns_total']} | {s['error_rate_pct']:.2f}% | "
                f"{s['turns_429_dsq']} | {s['client_p50_ms']:.0f} / {s['client_p95_ms']:.0f} | "
                f"{s['overhead_p50_ms']:.1f} / {s['overhead_p95_ms']:.1f} | {s['post_idle_overhead_p95_ms']:.1f} | "
                f"{s['median_agent_rss_mib']:.1f} | {c.get('used_ram_mib', 0):.0f} | "
                f"{c.get('namespace_pods_total', 0)} / {c.get('vpc_pod_ips_used', 0)} | {actors_str} |"
            )
        lines.append("")

    if k8s_density is not None and ate_density is not None and node_usd_hr is not None:
        eff_substrate_infra_hr = (
            substrate_infra_hr if substrate_infra_hr is not None else 3.0 * node_usd_hr
        )
        breakeven = find_breakeven_fleet_size(
            k8s_density,
            ate_density,
            observed_turns_hr,
            node_usd_hr=node_usd_hr,
            substrate_infra_hr=eff_substrate_infra_hr,
            pvc_gib_month=pvc_gib_month,
            checkpoint_usd=checkpoint_usd,
        )
        lines += [
            "## 3. Cost per 1,000 Session-Hours & Fleet Breakeven Analysis",
            "",
            f"Modeled from observed worker-node density (**Standard K8s Always-On:** {k8s_density:.1f} sessions/node vs. **Agent Substrate:** {ate_density:.1f} sessions/node at \\${node_usd_hr:.4f}/node-hr), amortizing fixed `ate-system` + PostgreSQL infra (\\${eff_substrate_infra_hr:.4f}/hr), PVC storage (\\${pvc_gib_month:.2f}/GiB-mo), and Cloud Storage checkpoints (\\${checkpoint_usd:.6f}/checkpoint at {observed_turns_hr:.1f} observed turns/session-hr).",
            "",
            f"- **Estimated breakeven fleet size:** ~**{breakeven or 'N/A'}** concurrent registered sessions (above this point, Agent Substrate lowers total cluster cost even after paying for the fixed control plane).",
            "",
            "| Fleet Size (Sessions) | Standard K8s Always-On (\\$ / 1k session-hrs) | Agent Substrate Total (\\$ / 1k session-hrs) | Savings |",
            "| ---: | ---: | ---: | ---: |",
        ]
        for fleet in [25, 50, 100, 250, 500, 1000, 5000]:
            k8s_c, ate_c = estimate_cost_per_1k_session_hours(
                fleet,
                k8s_density,
                ate_density,
                observed_turns_hr,
                node_usd_hr=node_usd_hr,
                substrate_infra_hr=eff_substrate_infra_hr,
                pvc_gib_month=pvc_gib_month,
                checkpoint_usd=checkpoint_usd,
            )
            pct = round(100.0 * (k8s_c - ate_c) / max(0.01, k8s_c), 1)
            lines.append(
                f"| {fleet:,} | \\${k8s_c:.2f} | \\${ate_c:.2f} | {pct:+.1f}% |"
            )
        lines.append("")
    elif k8s_density is not None and ate_density is not None:
        lines += [
            "## 3. Cost per 1,000 Session-Hours & Fleet Breakeven Analysis",
            "",
            "_Skipped: pass `--node-usd-hr` (and optional `--substrate-infra-hr`, `--pvc-gib-month`, `--checkpoint-usd`) with current regional rates from the [Google Cloud Pricing Calculator](https://cloud.google.com/products/calculator) to model fleet costs._",
            "",
        ]
    else:
        lines += [
            "## 3. Cost per 1,000 Session-Hours & Fleet Breakeven Analysis",
            "",
            "_Skipped: requires passing runs from both `k8s-always-on` and `substrate` arms._",
            "",
        ]
    return "\n".join(lines)


def generate_html_dashboard(
    by_arm: dict[str, list[dict[str, Any]]],
    turns_per_session_hr: float | None = None,
) -> str:
    """Self-contained HTML dashboard with inline SVG bar charts (no external CDN)."""
    _ = turns_per_session_hr
    bars_max = []
    bars_lat = []
    colors = ["#D93025", "#E37400", "#1A73E8", "#188038"]
    for idx, (label, steps) in enumerate(by_arm.items()):
        best = max_passing_step(steps)
        ref = best or steps[0]
        bars_max.append(
            (label, best["step_n"] if best else 0, colors[idx % len(colors)])
        )
        bars_lat.append(
            (label, ref["post_idle_overhead_p95_ms"], colors[idx % len(colors)])
        )

    def svg_bar_chart(
        title: str, items: list[tuple[str, float, str]], unit: str
    ) -> str:
        vmax = max((v for _, v, _ in items), default=1.0) or 1.0
        rows = []
        y = 48
        for name, val, col in items:
            w = max(4.0, (val / vmax) * 380.0)
            rows.append(
                f'<text x="12" y="{y + 16}" font-size="12" fill="#202124">{html.escape(name)}</text>'
                f'<rect x="330" y="{y}" width="{w:.1f}" height="24" rx="4" fill="{col}"/>'
                f'<text x="{338 + w:.1f}" y="{y + 16}" font-size="12" font-weight="700" fill="#202124">{val:.1f} {unit}</text>'
            )
            y += 38
        h = y + 16
        return (
            f'<svg viewBox="0 0 860 {h}" width="860" height="{h}" style="max-width:100%;background:#fff;border:1px solid #dadce0;border-radius:8px">'
            f'<text x="12" y="26" font-size="14" font-weight="700" fill="#202124">{html.escape(title)}</text>'
            + "".join(rows)
            + "</svg>"
        )

    chart1 = svg_bar_chart(
        "Max Concurrent Sessions Before SLO Break (Higher is Better)",
        bars_max,
        "sessions",
    )
    chart2 = svg_bar_chart(
        "Post-Idle Infrastructure Overhead p95 (Lower is Better)", bars_lat, "ms"
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <title>K8s vs. Agent Substrate Benchmark Dashboard</title>
  <style>
    body {{ font-family: Google Sans, Roboto, system-ui, sans-serif; background: #f8f9fa; color: #202124; margin: 24px auto; max-width: 980px; padding: 0 16px; }}
    .grid {{ display: grid; gap: 20px; }}
    pre {{ background: #fff; border: 1px solid #dadce0; border-radius: 8px; padding: 16px; overflow-x: auto; font-size: 12px; }}
  </style>
</head>
<body>
  <h1>Standard Kubernetes vs. Agent Substrate - Benchmark Dashboard</h1>
  <div class="grid">
    {chart1}
    {chart2}
  </div>
  <h2>Raw Summary JSON</h2>
  <pre>{html.escape(json.dumps(by_arm, indent=2))}</pre>
</body>
</html>
"""


def main() -> None:
    p = argparse.ArgumentParser(
        description="Generate K8s vs. Agent Substrate benchmark comparison report"
    )
    p.add_argument(
        "--inputs", nargs="+", required=True, help="Paths to step_summaries.json files"
    )
    p.add_argument("--out-md", required=True, help="Output Markdown report path")
    p.add_argument(
        "--out-html", required=True, help="Output standalone HTML dashboard path"
    )
    p.add_argument(
        "--turns-per-session-hr",
        type=float,
        default=None,
        help="Override observed turns/session-hr used for GCS checkpoint cost modeling",
    )
    p.add_argument(
        "--node-usd-hr",
        type=float,
        default=None,
        help="Worker node hourly rate (USD) from the Google Cloud Pricing Calculator; enables Section 3 cost modeling",
    )
    p.add_argument(
        "--substrate-infra-hr",
        type=float,
        default=None,
        help="Fixed ate-system + PostgreSQL hourly rate (USD); defaults to 3 * --node-usd-hr when omitted",
    )
    p.add_argument(
        "--pvc-gib-month",
        type=float,
        default=0.0,
        help="Per-GiB monthly Persistent Disk rate (USD) for Standard K8s PVCs",
    )
    p.add_argument(
        "--checkpoint-usd",
        type=float,
        default=0.0,
        help="Per-checkpoint Cloud Storage Class A write cost (USD)",
    )
    args = p.parse_args()

    by_arm = load_arm_runs(args.inputs)
    md = generate_markdown(
        by_arm,
        turns_per_session_hr=args.turns_per_session_hr,
        node_usd_hr=args.node_usd_hr,
        substrate_infra_hr=args.substrate_infra_hr,
        pvc_gib_month=args.pvc_gib_month,
        checkpoint_usd=args.checkpoint_usd,
    )
    html_out = generate_html_dashboard(by_arm, args.turns_per_session_hr)
    Path(args.out_md).write_text(md, encoding="utf-8")
    Path(args.out_html).write_text(html_out, encoding="utf-8")
    print(f"Wrote {args.out_md} and {args.out_html}")


if __name__ == "__main__":
    main()
