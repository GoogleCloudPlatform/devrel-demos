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
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from router import (
    ADVISOR_MODEL,
    EXECUTOR_MODEL,
    MODEL_PRICING_PER_1M,
    TOOL_SUBSETS,
    DecisionSignals,
    estimate_cost_usd,
)

REPO_ROOT = Path(__file__).resolve().parent

ORDERS: dict[str, dict[str, Any]] = {
    "ORD-6209": {
        "order_id": "ORD-6209",
        "item_name": "Apex QuietZone Headphones",
        "item_category": "electronics",
        "order_total_usd": 189.00,
        "sealed": False,
        "days_since_delivery": 11,
        "shipping_zone": "domestic_us",
        "payment_split": {"visa": 189.00},
    },
    "ORD-8420": {
        "order_id": "ORD-8420",
        "item_name": "Orthopedic Cat Bed (Small)",
        "item_category": "pet_supplies",
        "order_total_usd": 68.00,
        "sealed": True,
        "days_since_delivery": 5,
        "shipping_zone": "domestic_us",
        "payment_split": {"visa": 68.00},
        "exchange_variant_in_stock": {"XL": True},
    },
    "ORD-8892": {
        "order_id": "ORD-8892",
        "item_name": "Campfire Chef Bundle (Buy 2 Get 1 Free)",
        "item_category": "outdoor_kitchen_bundle",
        "order_total_usd": 280.00,
        "bundle_items": [
            {"sku": "OVN-160", "name": "Portable Cast-Iron Pizza Oven", "paid_usd": 160.00},
            {"sku": "GRD-120", "name": "Folding Camp Griddle", "paid_usd": 120.00},
            {"sku": "MUG-060", "name": "Insulated Camp Mug Set", "paid_usd": 0.00, "list_price_usd": 60.00, "promo_free_item": True},
        ],
        "promo_bundle": "BOGO_BUY2_GET1_FREE",
        "payment_split": {"promo_gift_card": 100.00, "visa": 180.00},
        "days_since_delivery": 28,
        "return_window_days": 30,
        "shipping_zone": "international_region_b",
        "return_shipping_quote_usd": 58.00,
    },
}


def get_order_details(order_id: str) -> dict[str, Any]:
    """Look up order status, bundle items, payment split, and shipping zone."""
    order = ORDERS.get(order_id.upper())
    return {"found": True, "order": order} if order else {"found": False, "error": f"Order {order_id} not found."}


def get_return_policy(item_category: str, shipping_zone: str = "domestic_us") -> dict[str, Any]:
    """Retrieve return window, deadline rules, and international defect shipping options."""
    return {
        "item_category": item_category,
        "shipping_zone": shipping_zone,
        "standard_return_window_days": 30,
        "deadline_rule": "Label creation / postmark date counts for eligibility, not warehouse arrival date.",
        "international_defect_shipping_rule": (
            "In international_region_b, when carrier return shipping exceeds $45 on a defective "
            "item under $300, offer: (a) a prepaid international defect return label for full refund, "
            "(b) a 35% partial keep-it credit if still usable, or (c) full refund with a disposal photo."
        ),
    }


def get_promo_proration_rules(promo_code: str, shipping_zone: str = "domestic_us") -> dict[str, Any]:
    """Retrieve BOGO clawback exceptions and split-payment refund priority rules."""
    return {
        "promo_code": promo_code,
        "bogo_clawback_rule": (
            "Normally returning a qualifying item from BOGO_BUY2_GET1_FREE deducts the $60 free item. "
            "DEFECT EXCEPTION: For a verified manufacturer defect (such as a snapped metal door hinge), "
            "the $60 clawback is waived—the buyer keeps the free mug set at $0 and receives the full $160."
        ),
        "split_payment_priority_rule": (
            "Normally split payments refund to the promo gift card first. "
            "REGION B DEFECT OVERRIDE: For verified defects on items >= $150 in international_region_b, "
            "refund the original credit card (Visa) first up to its paid amount ($180), so $160 goes back to Visa."
        ),
    }


def check_exchange_inventory(order_id: str, desired_variant: str) -> dict[str, Any]:
    """Check whether a replacement variant is in stock for immediate exchange."""
    variants = ORDERS.get(order_id.upper(), {}).get("exchange_variant_in_stock", {})
    normalized = {k.lower(): v for k, v in variants.items()}
    in_stock = bool(normalized.get(desired_variant.strip().lower(), False))
    available = [name for name, stocked in variants.items() if stocked]
    return {
        "order_id": order_id,
        "desired_variant": desired_variant,
        "in_stock": in_stock,
        "available_variants": available,
    }


def create_resolution(
    order_id: str,
    action: str,
    refund_amount_usd: float = 0.0,
    refund_destination: str = "original_payment",
    notes: str = "",
) -> dict[str, Any]:
    """Record a support resolution such as exchange, return_label, partial_credit, or full_refund."""
    return {
        "status": "recorded",
        "ticket_ref": f"RES-{order_id[-4:]}-OK",
        "order_id": order_id,
        "action": action,
        "refund_amount_usd": round(refund_amount_usd, 2),
        "refund_destination": refund_destination,
        "notes": notes,
    }


ALL_TOOLS: dict[str, Callable[..., Any]] = {
    "get_order_details": get_order_details,
    "get_return_policy": get_return_policy,
    "get_promo_proration_rules": get_promo_proration_rules,
    "check_exchange_inventory": check_exchange_inventory,
    "create_resolution": create_resolution,
}


@dataclass
class AgentRunResult:
    response_text: str
    advisor_consulted: bool
    advisor_consult_count: int
    tool_trace: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    cost_usd: float = 0.0


def _import_model_consult_tool():
    try:
        from google.adk.tools import ModelConsultTool

        return ModelConsultTool
    except ImportError:
        from google.adk.tools.model_consult import ModelConsultTool

        return ModelConsultTool


def _import_observability_plugin():
    for mod_path in (
        "google.adk.plugins",
        "google.adk.plugins.model_consult_observability_plugin",
        "google.adk.tools.model_consult",
    ):
        try:
            mod = __import__(mod_path, fromlist=["ModelConsultObservabilityPlugin"])
            cls = getattr(mod, "ModelConsultObservabilityPlugin", None)
            if cls is not None:
                return cls
        except ImportError:
            continue
    return None


def build_executor_agent(tool_subset: list[str] | None = None):
    from google.adk.agents import Agent
    from google.genai import types

    ModelConsultTool = _import_model_consult_tool()
    names = tool_subset or list(ALL_TOOLS.keys())
    scoped_tools = [ALL_TOOLS[n] for n in names if n in ALL_TOOLS]

    consult_tool = ModelConsultTool(
        model=ADVISOR_MODEL,
        max_uses=1,
        session_max_uses=2,
        thinking_level="medium",
        max_output_tokens=4096,
        executor_instruction=(
            "Handle straightforward exchanges and single-policy returns directly with your domain "
            "tools WITHOUT calling model_consult. Call model_consult ONLY when tool outputs show "
            "multiple overlapping or conflicting rules (such as BOGO defect exceptions combined "
            "with split-payment refund priority and international shipping thresholds). "
            "Then record the final resolution yourself using create_resolution."
        ),
    )

    return Agent(
        name="returns_executor",
        model=EXECUTOR_MODEL,
        generate_content_config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level="low"),
        ),
        instruction=(
            "You are an e-commerce returns specialist. Look up order details and applicable "
            "policies using your tools, record the exact resolution via create_resolution, "
            "and reply concisely with exact amounts, refund destination, and next steps."
        ),
        tools=[consult_tool, *scoped_tools],
    )


async def run_agent(
    case: dict[str, Any],
    signals: DecisionSignals,
    tool_subset: list[str],
) -> AgentRunResult:
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    t0 = time.perf_counter()
    agent = build_executor_agent(tool_subset)
    session_service = InMemorySessionService()

    plugin_cls = _import_observability_plugin()
    obs_plugin = None
    if plugin_cls is not None:
        try:
            obs_plugin = plugin_cls(prices=MODEL_PRICING_PER_1M)
        except TypeError:
            obs_plugin = plugin_cls()
    runner_kwargs: dict[str, Any] = {
        "agent": agent,
        "app_name": "gemini_ai_routing",
        "session_service": session_service,
    }
    if obs_plugin is not None:
        runner_kwargs["plugins"] = [obs_plugin]

    try:
        runner = Runner(**runner_kwargs)
    except TypeError:
        runner_kwargs.pop("plugins", None)
        runner = Runner(**runner_kwargs)

    session_id = f"{case['id']}-{int(time.time() * 1000)}"
    await session_service.create_session(
        app_name="gemini_ai_routing", user_id="codelab_user", session_id=session_id
    )

    prompt = (
        f"Triage: category={signals.category}, P(defect)={signals.is_defect:.2f}\n"
        f"Order Context: {json.dumps(case.get('order') or {})}\n"
        f"Customer Message: {case['message']}"
    )
    msg = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])

    final_parts: list[str] = []
    tool_trace: list[str] = []
    exec_in = exec_out = exec_thought = consult_count = 0

    async for event in runner.run_async(
        user_id="codelab_user", session_id=session_id, new_message=msg
    ):
        um = getattr(event, "usage_metadata", None)
        if um is not None:
            exec_in += int(getattr(um, "prompt_token_count", 0) or 0)
            exec_out += int(getattr(um, "candidates_token_count", 0) or 0)
            exec_thought += int(getattr(um, "thoughts_token_count", 0) or 0)

        get_fcs = getattr(event, "get_function_calls", None)
        if callable(get_fcs):
            for fc in get_fcs() or []:
                fc_name = str(getattr(fc, "name", "") or "")
                if fc_name:
                    tool_trace.append(fc_name)
                if "consult" in fc_name.lower():
                    consult_count += 1

        is_final = getattr(event, "is_final_response", None)
        if callable(is_final) and is_final():
            content = getattr(event, "content", None)
            for part in getattr(content, "parts", None) or []:
                if getattr(part, "text", None):
                    final_parts.append(part.text)

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    cost: float | None = None
    if obs_plugin is not None and hasattr(obs_plugin, "stats"):
        stats = obs_plugin.stats
        consult_count = int(getattr(stats, "successful_consults", consult_count) or 0)
        est = obs_plugin.estimate_cost(stats) if hasattr(obs_plugin, "estimate_cost") else None
        if est is not None:
            cost = round(float(est), 8)
        else:
            adv_cost = sum(
                estimate_cost_usd(
                    model_name,
                    int(getattr(u, "prompt_tokens", 0) or 0),
                    int(getattr(u, "output_tokens", 0) or 0),
                    int(getattr(u, "thoughts_tokens", 0) or 0),
                )
                for model_name, u in (getattr(stats, "advisor_usage", None) or {}).items()
            )
            cost = round(estimate_cost_usd(EXECUTOR_MODEL, exec_in, exec_out, exec_thought) + adv_cost, 8)

    if cost is None:
        cost = round(estimate_cost_usd(EXECUTOR_MODEL, exec_in, exec_out, exec_thought), 8)

    return AgentRunResult(
        response_text="\n".join(final_parts).strip() or "Resolution recorded.",
        advisor_consulted=consult_count > 0,
        advisor_consult_count=consult_count,
        tool_trace=tool_trace,
        latency_ms=elapsed_ms,
        cost_usd=cost,
    )


async def _demo() -> None:
    cases = {c["id"]: c for c in json.loads((REPO_ROOT / "data" / "cases.json").read_text())}
    runs = [
        (
            "CASE A — Routine Sealed Exchange (Expect 0 Advisor Consults)",
            cases["cat_bed_exchange"],
            DecisionSignals(0.99, 0.01, 0.02, "return_or_exchange", 0.97, 1.05),
        ),
        (
            "CASE B — 4-Clause BOGO + Split Payment + Customs Defect (Expect 1 Advisor Consult)",
            cases["bogo_bundle_defect"],
            DecisionSignals(0.99, 0.01, 0.97, "damaged_or_defective", 0.94, 1.35),
        ),
    ]

    print(f"\n=== ADK ModelConsultTool ({EXECUTOR_MODEL} executor + {ADVISOR_MODEL} advisor) ===\n")
    for title, case, sig in runs:
        tools = TOOL_SUBSETS[sig.category]
        print(f"▶ {title}")
        res = await run_agent(case, sig, tools)
        trace_str = " -> ".join(res.tool_trace) if res.tool_trace else "(none)"
        print(f"  Tool trace:        {trace_str}")
        print(f"  Advisor consulted: {res.advisor_consulted} (count={res.advisor_consult_count})")
        print(f"  Latency / Cost:    {res.latency_ms:.0f}ms | ${res.cost_usd:.5f}")
        print(f"  Reply:\n    {res.response_text}\n")


if __name__ == "__main__":
    asyncio.run(_demo())
