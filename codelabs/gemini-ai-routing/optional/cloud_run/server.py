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

import json
import logging
import os
import sys
import time
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Response
from pydantic import BaseModel

from agent import run_agent
from router import (
    ADVISOR_MODEL,
    DECISIONS_MODEL,
    choose_route,
    estimate_cost_usd,
    evaluate_decisions,
    run_fast_model,
    try_tracking_lookup,
)

_logger = logging.getLogger("gemini_ai_router")
if not _logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False

_tracer = None
if os.getenv("ENABLE_CLOUD_TRACE", "false").lower() == "true":
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        _provider = TracerProvider(resource=Resource.create({"service.name": "gemini-ai-router"}))
        _provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter()))
        trace.set_tracer_provider(_provider)
        _tracer = trace.get_tracer("gemini-ai-router")
    except Exception:
        _tracer = None


def _span(name: str):
    return _tracer.start_as_current_span(name) if _tracer is not None else nullcontext()


class RouteRequest(BaseModel):
    id: str | None = None
    department: str = "retail_returns"
    channel: str = "web_chat"
    message: str
    order: dict[str, Any] | None = None
    image_path: str | None = None
    image_base64: str | None = None
    image_mime_type: str = "image/jpeg"
    image_resolution: str = "low"


app = FastAPI(title="Gemini AI Router")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/route")
async def route_request(req: RouteRequest, response: Response) -> dict[str, Any]:
    t0 = time.perf_counter()
    case = req.model_dump()
    case["id"] = case.get("id") or f"req-{uuid.uuid4().hex[:8]}"

    with _span("route_request"):
        shortcut = try_tracking_lookup(case)
        if shortcut is not None:
            decision, reply = shortcut
            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            payload = {
                "id": case["id"],
                "route": decision.route,
                "target_model": decision.target_model,
                "thinking_level": decision.thinking_level,
                "confidence": 1.0,
                "advisor_consulted": False,
                "escalated_any": False,
                "router_latency_ms": total_ms,
                "total_latency_ms": total_ms,
                "router_cost_usd": 0.0,
                "total_cost_usd": 0.0,
                "reply": reply,
            }
            _emit_headers_and_log(case, payload, response)
            return payload

        from google import genai

        decisions_client = genai.Client(http_options={"api_version": "v1beta"})
        with _span("decisions_api_pre_route"):
            sig = evaluate_decisions(case, decisions_client)
        decision = choose_route(case, sig)
        router_cost = estimate_cost_usd(DECISIONS_MODEL, sig.input_tokens, sig.output_tokens)

        downstream_cost = 0.0
        advisor_consulted = False
        reply = ""

        if decision.route == "block":
            reply = "I can only help with valid store order, delivery, return, or billing requests."
        elif decision.route == "human":
            reply = "Your request has been routed to a support specialist for manual review."
        elif decision.route == "fast":
            with _span("downstream_fast_model"):
                reply, _, downstream_cost = run_fast_model(case, sig, genai.Client())
        else:
            with _span("adk_executor_agent"):
                res = await run_agent(case, sig, decision.tool_subset)
                reply = res.response_text
                downstream_cost = res.cost_usd
                advisor_consulted = res.advisor_consulted

        total_ms = round((time.perf_counter() - t0) * 1000, 1)
        payload = {
            "id": case["id"],
            "route": decision.route,
            "target_model": decision.target_model,
            "thinking_level": decision.thinking_level,
            "confidence": sig.category_confidence,
            "advisor_consulted": advisor_consulted,
            "advisor_model": ADVISOR_MODEL if advisor_consulted else None,
            "escalated_any": advisor_consulted or decision.route == "human",
            "router_latency_ms": sig.latency_ms,
            "total_latency_ms": total_ms,
            "router_cost_usd": router_cost,
            "total_cost_usd": round(router_cost + downstream_cost, 8),
            "reply": reply,
        }
        _emit_headers_and_log(case, payload, response)
        return payload


def _emit_headers_and_log(case: dict[str, Any], payload: dict[str, Any], response: Response) -> None:
    response.headers["X-Routed-Tier"] = str(payload["route"])
    response.headers["X-Routed-Model"] = str(payload["target_model"])
    response.headers["X-Thinking-Level"] = str(payload["thinking_level"])
    response.headers["X-Router-Confidence"] = f"{payload['confidence']:.4f}"
    response.headers["X-Advisor-Consulted"] = str(payload["advisor_consulted"]).lower()

    _logger.info(
        json.dumps(
            {
                "event": "ai_routing_decision",
                "severity": "INFO",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "department": case.get("department", "retail_returns"),
                "channel": case.get("channel", "web_chat"),
                **{k: v for k, v in payload.items() if k != "reply"},
            }
        )
    )
