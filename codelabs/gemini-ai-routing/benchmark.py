#!/usr/bin/env python3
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

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from google import genai

from agent import run_agent
from router import (
    ADVISOR_MODEL,
    DECISIONS_MODEL,
    build_input_blocks,
    choose_route,
    estimate_cost_usd,
    evaluate_decisions,
    run_fast_model,
    try_tracking_lookup,
)

REPO_ROOT = Path(__file__).resolve().parent


def run_advanced_baseline(cases: list[dict[str, Any]], client: Any) -> dict[str, dict[str, float]]:
    baseline: dict[str, dict[str, float]] = {}
    print(f"\n[1/2] Running Always-Advanced baseline ({ADVISOR_MODEL}) on {len(cases)} cases...")
    for case in cases:
        t0 = time.perf_counter()
        interaction = client.interactions.create(
            model=ADVISOR_MODEL,
            system_instruction="You are an e-commerce support agent. Answer clearly in under 3 sentences.",
            input=build_input_blocks(case),
            generation_config={"thinking_level": "medium"},
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        usage = getattr(interaction, "usage", None)
        cost = estimate_cost_usd(
            ADVISOR_MODEL,
            input_tokens=int(getattr(usage, "total_input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "total_output_tokens", 0) or 0),
            thought_tokens=int(getattr(usage, "total_thought_tokens", 0) or 0),
        )
        baseline[case["id"]] = {"latency_ms": ms, "cost_usd": cost}
        print(f"  {case['id']:<26} {ms:>6.0f}ms  ${cost:.5f}")
    return baseline


async def run_routed_benchmark(
    cases: list[dict[str, Any]],
    decisions_client: Any,
    interactions_client: Any,
    baseline: dict[str, dict[str, float]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    print("\n[2/2] Running Intelligent Model Router (Deterministic Rules + Decisions API + ADK Model Consult)...")
    print(f"{'CASE ID':<26} {'ROUTE':<8} {'MODEL':<22} {'CONF':>5} {'ADV':>4} {'MS':>6} {'ROUTED $':>10} {'BASE $':>9}")
    print("-" * 98)

    for case in cases:
        t0 = time.perf_counter()
        order = case.get("order") or {}
        base = baseline[case["id"]]

        shortcut = try_tracking_lookup(case)
        if shortcut is not None:
            decision, _ = shortcut
            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            row = {
                "case_id": case["id"],
                "department": case.get("department", "retail_returns"),
                "channel": case.get("channel", "web_chat"),
                "order_total_usd": float(order.get("order_total_usd") or 0.0),
                "prior_missing_claims": int(order.get("prior_missing_claims") or 0),
                "category": "tracking",
                "route": decision.route,
                "target_model": decision.target_model,
                "confidence": 1.0,
                "complexity_score": 0.0,
                "advisor_consulted": False,
                "router_cost_usd": 0.0,
                "total_cost_usd": 0.0,
                "baseline_cost_usd": base["cost_usd"],
                "savings_usd": base["cost_usd"],
                "total_latency_ms": total_ms,
                "baseline_latency_ms": base["latency_ms"],
            }
            rows.append(row)
            print(
                f"{case['id']:<26} {decision.route:<8} {decision.target_model:<22} "
                f"{1.0:>5.2f} {'-':>4} {total_ms:>6.0f} ${0.0:>9.5f} ${base['cost_usd']:>8.5f}"
            )
            continue

        sig = evaluate_decisions(case, decisions_client)
        decision = choose_route(case, sig)
        router_cost = estimate_cost_usd(DECISIONS_MODEL, sig.input_tokens, sig.output_tokens)

        downstream_cost = 0.0
        advisor_consulted = False

        if decision.route == "fast":
            _, _, downstream_cost = run_fast_model(case, sig, interactions_client)
        elif decision.route == "agent":
            res = await run_agent(case, sig, decision.tool_subset)
            downstream_cost = res.cost_usd
            advisor_consulted = res.advisor_consulted

        total_ms = round((time.perf_counter() - t0) * 1000, 1)
        total_cost = round(router_cost + downstream_cost, 8)
        rows.append(
            {
                "case_id": case["id"],
                "department": case.get("department", "retail_returns"),
                "channel": case.get("channel", "web_chat"),
                "order_total_usd": float(order.get("order_total_usd") or 0.0),
                "prior_missing_claims": int(order.get("prior_missing_claims") or 0),
                "category": sig.category,
                "route": decision.route,
                "target_model": decision.target_model,
                "confidence": sig.category_confidence,
                "complexity_score": sig.complexity_score,
                "advisor_consulted": advisor_consulted,
                "router_cost_usd": router_cost,
                "total_cost_usd": total_cost,
                "baseline_cost_usd": base["cost_usd"],
                "savings_usd": round(base["cost_usd"] - total_cost, 8),
                "total_latency_ms": total_ms,
                "baseline_latency_ms": base["latency_ms"],
            }
        )
        adv = "YES" if advisor_consulted else "-"
        print(
            f"{case['id']:<26} {decision.route:<8} {decision.target_model:<22} "
            f"{sig.category_confidence:>5.2f} {adv:>4} {total_ms:>6.0f} "
            f"${total_cost:>9.5f} ${base['cost_usd']:>8.5f}"
        )

    return rows


async def main() -> None:
    cases = json.loads((REPO_ROOT / "data" / "cases.json").read_text())
    decisions_client = genai.Client(http_options={"api_version": "v1beta"})
    interactions_client = genai.Client()

    baseline = run_advanced_baseline(cases, interactions_client)
    rows = await run_routed_benchmark(cases, decisions_client, interactions_client, baseline)

    out_file = REPO_ROOT / "routing_results.jsonl"
    with out_file.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")

    tot_base = sum(r["baseline_cost_usd"] for r in rows)
    tot_routed = sum(r["total_cost_usd"] for r in rows)
    tot_router = sum(r["router_cost_usd"] for r in rows)
    pct_saved = ((tot_base - tot_routed) / tot_base * 100) if tot_base else 0.0
    esc_count = sum(1 for r in rows if r["advisor_consulted"] or r["route"] == "human")
    base_p50 = statistics.median(r["baseline_latency_ms"] for r in rows)
    routed_p50 = statistics.median(r["total_latency_ms"] for r in rows)
    counts = Counter(r["route"] for r in rows)

    print("\n" + "=" * 76)
    print("BEFORE vs. AFTER SCORECARD")
    print("=" * 76)
    for route, cnt in counts.most_common():
        print(f"  {route:<16}: {cnt:>2d} ({cnt / len(rows) * 100:>5.1f}%)")
    print("-" * 76)
    print(f"  Always-Advanced Cost / 1K reqs:   ${(tot_base / len(rows)) * 1000:>6.2f}  (P50 {base_p50:.0f}ms)")
    print(f"  Routed System Cost / 1K reqs:     ${(tot_routed / len(rows)) * 1000:>6.2f}  (P50 {routed_p50:.0f}ms)")
    print(f"  Decisions API routing cost total: ${tot_router:.5f}  (0 output tokens)")
    print(f"  Net Cost Reduction:               {pct_saved:.1f}%")
    print(f"  Escalations (Advisor + Human):    {esc_count}/{len(rows)} ({esc_count / len(rows) * 100:.1f}%)")
    print("=" * 76)
    print(f"\nExported telemetry to {out_file.name} (ready for optional BigQuery threshold tuning).\n")


if __name__ == "__main__":
    asyncio.run(main())
