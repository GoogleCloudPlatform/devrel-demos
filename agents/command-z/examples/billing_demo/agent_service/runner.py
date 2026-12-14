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

"""Gemini 4 Hydrogen tool-calling agent loop (zero Spanner, GCS, or Cloud Tasks credentials)."""

from __future__ import annotations

import datetime
import logging
from typing import Any, Callable

import httpx

from command_z import config
from command_z.auth import build_service_auth_headers
from command_z.telemetry import TraceContext, emit_span, new_trace_context
from command_z.vertex_client import call_vertex_gemini
from examples.billing_demo.tool_registry import AGENT_TOOLS

__all__ = ["fetch_gateway_tool_declarations", "run_agent_loop"]

logger = logging.getLogger(__name__)
ToolCaller = Callable[[str, str, dict[str, Any], bool, TraceContext], tuple[int, dict[str, Any]]]


def fetch_gateway_tool_declarations(
    gateway_url: str,
    auth_mode: str,
    trace_ctx: TraceContext | None = None,
) -> list[dict[str, Any]]:
    """Fetch live tool declarations from command-z-gateway so custom connectors reach the model."""
    base = gateway_url.rstrip("/")
    if not base:
        return AGENT_TOOLS
    try:
        headers = build_service_auth_headers(
            target_url=base,
            auth_mode=auth_mode,
            local_principal="local-agent",
            traceparent=trace_ctx.traceparent_header() if trace_ctx else None,
        )
        resp = httpx.get(f"{base}/v1/tools/metadata", headers=headers, timeout=10.0)
        resp.raise_for_status()
        decls = resp.json().get("declarations")
        if isinstance(decls, list) and decls:
            return decls
        logger.warning(
            "Tool gateway %s/v1/tools/metadata returned empty declarations; falling back to static AGENT_TOOLS.",
            base,
        )
    except Exception as exc:
        logger.warning(
            "Failed to fetch live tool declarations from %s/v1/tools/metadata (%s); "
            "falling back to static AGENT_TOOLS (custom connectors will not be offered to the model).",
            base,
            exc,
        )
    return AGENT_TOOLS


def _http_gateway_tool_caller(
    gateway_url: str,
    auth_mode: str,
) -> ToolCaller:
    base = gateway_url.rstrip("/")

    def _call(
        run_id: str,
        tool_name: str,
        args: dict[str, Any],
        untrusted_input: bool,
        trace_ctx: TraceContext,
    ) -> tuple[int, dict[str, Any]]:
        headers = build_service_auth_headers(
            target_url=base,
            auth_mode=auth_mode,
            local_principal="local-agent",
            traceparent=trace_ctx.traceparent_header(),
        )
        resp = httpx.post(
            f"{base}/v1/tools/execute",
            headers=headers,
            json={
                "run_id": run_id,
                "tool_name": tool_name,
                "args": args,
                "untrusted_input": untrusted_input,
            },
            timeout=45.0,
        )
        try:
            body = resp.json()
        except Exception:
            body = {"error": resp.text[:400]}
        return resp.status_code, body

    return _call


def run_agent_loop(
    *,
    run_id: str,
    scenario_key: str,
    task_prompt: str,
    system_instruction: str,
    untrusted_input: bool = False,
    gateway_url: str = "",
    auth_mode: str = "local",
    tool_caller: ToolCaller | None = None,
    tool_declarations: list[dict[str, Any]] | None = None,
    trace_ctx: TraceContext | None = None,
    max_turns: int = 16,
) -> dict[str, Any]:
    """Run Gemini 4 Hydrogen loop forwarding every tool call strictly to command-z-gateway."""
    t_start = datetime.datetime.now(datetime.timezone.utc)
    ctx = trace_ctx or new_trace_context()
    resolved_gateway_url = gateway_url or config.GATEWAY_SERVICE_URL
    caller_fn = tool_caller or _http_gateway_tool_caller(
        resolved_gateway_url,
        auth_mode,
    )
    active_tools = (
        tool_declarations
        if tool_declarations is not None
        else (
            fetch_gateway_tool_declarations(resolved_gateway_url, auth_mode, ctx)
            if tool_caller is None and resolved_gateway_url
            else AGENT_TOOLS
        )
    )

    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": task_prompt}]}]
    trace_calls: list[dict[str, Any]] = []
    touched_gcs: list[dict[str, Any]] = []
    queued_tasks: list[dict[str, Any]] = []
    caller_principal = "local-agent"
    final_text = ""
    quarantined_mid_run = False
    hit_turn_limit = False
    emails_sent_immediately = 0

    for turn in range(max_turns):
        if quarantined_mid_run:
            break
        resp = call_vertex_gemini(
            model=config.AGENT_MODEL,
            contents=contents,
            system_instruction=system_instruction,
            tools=active_tools,
            thinking_level="LOW",
        )
        cands = resp.get("candidates") or []
        if not cands:
            break
        model_parts = (cands[0].get("content") or {}).get("parts") or []

        echo_parts = []
        fn_calls = []
        for p in model_parts:
            if p.get("thought") and "functionCall" not in p and "thoughtSignature" not in p:
                continue
            echo_parts.append(p)
            if "functionCall" in p:
                fn_calls.append(p["functionCall"])
            elif "text" in p and not p.get("thought"):
                final_text = p["text"]

        contents.append({"role": "model", "parts": echo_parts})
        if not fn_calls:
            break

        fn_response_parts = []
        for fc in fn_calls:
            fn_name = fc["name"]
            fn_args = fc.get("args") or {}
            status_code, payload = caller_fn(run_id, fn_name, fn_args, untrusted_input, ctx)
            if payload.get("caller_principal"):
                caller_principal = str(payload["caller_principal"])

            if status_code == 403 and payload.get("error") == "RUN_QUARANTINED":
                quarantined_mid_run = True
                tool_out = payload
            else:
                tool_out = payload.get("result", payload)
                if fn_name in ("delete_invoice_file", "update_billing_policy") and isinstance(tool_out, dict):
                    if tool_out.get("action") != "noop_missing" and tool_out.get("object_name"):
                        touched_gcs.append(tool_out)
                elif fn_name == "send_customer_email" and isinstance(tool_out, dict):
                    if tool_out.get("status") == "held_in_cloud_tasks":
                        queued_tasks.append(tool_out)
                    elif tool_out.get("status") == "sent_irreversible":
                        emails_sent_immediately += 1

            trace_calls.append(
                {
                    "turn": turn + 1,
                    "tool": fn_name,
                    "reversibility": payload.get("reversibility"),
                    "status_code": status_code,
                    "args": fn_args,
                    "result": tool_out,
                }
            )
            fr: dict[str, Any] = {
                "functionResponse": {
                    "name": fn_name,
                    "response": {"result": tool_out},
                }
            }
            if fc.get("id"):
                fr["functionResponse"]["id"] = fc["id"]
            fn_response_parts.append(fr)

            if quarantined_mid_run:
                final_text = f"Run quarantined at Tool Gateway on turn {turn + 1}."
                break

        contents.append({"role": "user", "parts": fn_response_parts})
        if turn == max_turns - 1:
            hit_turn_limit = True

    t_end = datetime.datetime.now(datetime.timezone.utc)
    final_status = (
        "quarantined" if quarantined_mid_run else ("truncated" if hit_turn_limit else "completed")
    )

    span_res = emit_span(
        ctx=ctx,
        display_name="command_z.agent.run",
        start_time=t_start,
        end_time=t_end,
        attributes={
            "command_z.run_id": run_id,
            "command_z.scenario": scenario_key,
            "command_z.model": config.AGENT_MODEL,
            "command_z.tool_calls": len(trace_calls),
            "command_z.status": final_status,
            "command_z.caller_principal": caller_principal,
        },
    )

    return {
        "run_id": run_id,
        "scenario": scenario_key,
        "status": final_status,
        "agent_model": config.AGENT_MODEL,
        "agent_reply": final_text,
        "caller_principal": caller_principal,
        "trace_id": span_res.get("trace_id", ctx.trace_id),
        "trace_url": span_res.get("console_url", ctx.console_url()),
        "trace_calls": trace_calls,
        "touched_gcs": touched_gcs,
        "queued_tasks": queued_tasks,
        "emails_sent_immediately": emails_sent_immediately,
        "ended_at": t_end.isoformat(),
    }
