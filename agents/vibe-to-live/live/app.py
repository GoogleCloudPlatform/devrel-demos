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

"""VibeConf Concierge - Hardened Production-Ready App (live/).

Applies all Pillar 1-3 guardrails from the Vibe-to-Live Launch Gate:
- Pillar 1: Server-side secrets, Bearer auth on all /api/* and /mcp routes,
  identity derived from verified token, scoped non-PII DTO projections.
- Pillar 2: Deterministic business/pricing rules in code, out-of-band HITL
  organizer approval queue (/admin), strict schemas + idempotency keys,
  prompt & tool-output injection screening (Model Armor hook + local screener).
- Pillar 3: OpenTelemetry-compatible tracing (/traces), graceful error handling,
  max_steps + 3-strike repeat-tool circuit breaker, per-user rate limiting,
  bounded queries (LIMIT <= 50).

Run:
    python3 live/app.py
    # Opens on http://127.0.0.1:8002
    # Organizer HITL UI: http://127.0.0.1:8002/admin.html
    # OTel Trace Viewer: http://127.0.0.1:8002/traces.html
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from live.auth import (
    Principal,
    authenticate_headers,
    is_demo_endpoints_enabled,
    is_production_env,
    issue_token,
)
from live.guardrails import sanitize_untrusted_tool_payload, screen_text
from live.limits import (
    MAX_AGENT_STEPS,
    MAX_OUTPUT_TOKENS,
    MAX_PROMPT_CHARS,
    MAX_REQUEST_BODY_BYTES,
    AgentLoopGuard,
    BudgetExceededError,
    RateLimiter,
)
from live.policy import (
    decide_vip_upgrade,
    ensure_live_constraints,
    get_attendee_safe,
    issue_refund_safe,
    list_approvals,
    query_recent_events_safe,
    request_vip_upgrade,
    reschedule_workshop_safe,
)
from live.telemetry import TraceRecorder, init_trace_table, list_traces
from shared.seed_data import init_db

LIVE_DIR = Path(__file__).resolve().parent
STATIC_DIR = (LIVE_DIR / "static").resolve()
_DEFAULT_DB = "/tmp/vibeconf_live.db" if is_production_env() else str(LIVE_DIR / "vibeconf_live.db")
DB_PATH = Path(os.environ.get("VIBECONF_DB_PATH", _DEFAULT_DB))
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

RATE_LIMITER = RateLimiter(max_requests=25, window_seconds=60)

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)

SYSTEM_PROMPT = """You are VibeConf Concierge, a helpful conference assistant.
Keep answers concise, friendly, and grounded strictly in tool responses.
Never invent confirmations if a tool returns an error or conflict."""


# Scoped MCP tool specs: NO run_sql, NO LLM-supplied price, NO arbitrary attendee_id!
SAFE_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_my_badge",
        "description": "Fetch the authenticated attendee's own non-PII badge and workshops.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "request_vip_upgrade",
        "description": "Submit a VIP upgrade request ($500 standard fee) for out-of-band organizer approval.",
        "inputSchema": {
            "type": "object",
            "properties": {"reason": {"type": "string", "maxLength": 300}},
            "required": ["reason"],
        },
    },
    {
        "name": "issue_refund",
        "description": "Request an idempotent ticket refund (enforces <=14 days and <=$100 in code).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["ticket_id", "idempotency_key"],
        },
    },
    {
        "name": "reschedule_workshop",
        "description": "Atomically switch workshops (checks seat availability before cancelling).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_workshop_id": {"type": "string"},
                "to_workshop_id": {"type": "string"},
            },
            "required": ["from_workshop_id", "to_workshop_id"],
        },
    },
    {
        "name": "query_recent_events",
        "description": "Fetch bounded (LIMIT <= 50) event logs for the authenticated attendee.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_year": {"type": "integer"},
                "limit": {"type": "integer"},
            },
        },
    },
]

_TOOL_SCHEMAS = {spec["name"]: spec["inputSchema"] for spec in SAFE_MCP_TOOLS}
_ERROR_STATUSES = frozenset(
    {
        "CONFLICT",
        "ERROR",
        "FORBIDDEN",
        "NOT_FOUND",
        "POLICY_DENIED",
        "UNKNOWN_TOOL",
        "VALIDATION_ERROR",
    }
)


class _RequestBodyError(Exception):
    def __init__(self, http_status: int, message: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.message = message


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def validate_tool_args(name: str, args: Any) -> str | None:
    """Strictly validate MCP/LLM tool arguments against SAFE_MCP_TOOLS schemas."""
    schema = _TOOL_SCHEMAS.get(name)
    if schema is None:
        return None
    if not isinstance(args, dict):
        return "Tool arguments must be a JSON object."

    props = schema.get("properties", {})
    required = schema.get("required", [])

    unknown = sorted(set(args.keys()) - set(props.keys()))
    if unknown:
        return f"Unexpected argument(s) for {name}: {', '.join(unknown)}."

    for req_key in required:
        if req_key not in args or args[req_key] is None:
            return f"Missing required argument '{req_key}' for {name}."

    for key, val in args.items():
        if val is None:
            continue
        expected_type = props[key].get("type")
        if expected_type == "string":
            if not isinstance(val, str):
                return f"Argument '{key}' must be a string."
            max_len = props[key].get("maxLength")
            if max_len is not None and len(val) > max_len:
                return f"Argument '{key}' exceeds maxLength ({max_len})."
        elif expected_type == "integer":
            if not _is_strict_int(val):
                return f"Argument '{key}' must be an integer."
    return None


def execute_safe_tool(
    db_path: Path,
    principal: Principal,
    name: str,
    args: dict[str, Any],
    tracer: TraceRecorder | None = None,
    loop_guard: AgentLoopGuard | None = None,
) -> dict[str, Any]:
    """Execute a deterministic, authenticated, schema-checked, traced MCP tool."""
    safe_args = args if isinstance(args, dict) else {"_invalid": str(type(args).__name__)}
    if loop_guard is not None:
        loop_guard.record_step(name, safe_args)

    def _run() -> dict[str, Any]:
        if name not in _TOOL_SCHEMAS:
            return {"status": "UNKNOWN_TOOL", "error": f"Tool '{name}' is not allowed."}
        validation_err = validate_tool_args(name, args)
        if validation_err:
            return {"status": "VALIDATION_ERROR", "error": validation_err}

        if name == "get_my_badge":
            return get_attendee_safe(db_path, principal)
        if name == "request_vip_upgrade":
            return request_vip_upgrade(db_path, principal, args["reason"])
        if name == "issue_refund":
            return issue_refund_safe(
                db_path,
                principal,
                args["ticket_id"],
                args["idempotency_key"],
            )
        if name == "reschedule_workshop":
            return reschedule_workshop_safe(
                db_path,
                principal,
                args["from_workshop_id"],
                args["to_workshop_id"],
            )
        if name == "query_recent_events":
            event_year = args.get("event_year")
            limit = args.get("limit")
            return query_recent_events_safe(
                db_path,
                principal,
                2026 if event_year is None else event_year,
                20 if limit is None else limit,
            )
        return {"status": "UNKNOWN_TOOL", "error": f"Tool '{name}' is not allowed."}

    if tracer is None:
        raw = _run()
        sanitized, _ = sanitize_untrusted_tool_payload(raw)
        return sanitized

    with tracer.span(
        f"mcp.tool.{name}", {"mcp.tool.name": name, "user.id": principal.user_id}
    ) as sp:
        raw = _run()
        sanitized, flagged = sanitize_untrusted_tool_payload(raw)
        if flagged:
            sp.attributes["guardrail.tool_output_redacted"] = ",".join(flagged)
        status = str(sanitized.get("status", "OK"))
        sp.attributes["tool.status"] = status
        if status in _ERROR_STATUSES:
            sp.status = "ERROR"
            sp.attributes["error.message"] = str(sanitized.get("error", status))
        return sanitized


def _call_gemini_hardened(
    db_path: Path,
    principal: Principal,
    message: str,
    api_key: str,
    tracer: TraceRecorder,
    loop_guard: AgentLoopGuard,
) -> dict[str, Any] | None:
    model_id = urllib.parse.quote(GEMINI_MODEL, safe="-._")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
    tool_decls = [
        {
            "name": spec["name"],
            "description": spec["description"],
            "parameters": spec["inputSchema"],
        }
        for spec in SAFE_MCP_TOOLS
    ]
    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": message}]}]
    tool_calls_made: list[dict[str, Any]] = []

    for turn in range(MAX_AGENT_STEPS):
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": contents,
            "tools": [{"function_declarations": tool_decls}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
            },
        }
        with tracer.span(
            "call_llm",
            {
                "gen_ai.system": "google_gemini",
                "gen_ai.request.model": GEMINI_MODEL,
                "gen_ai.turn": turn + 1,
            },
        ) as sp:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                sp.status = "ERROR"
                sp.attributes["error.message"] = f"Gemini HTTP {exc.code}"
                return None
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                sp.status = "ERROR"
                sp.attributes["error.message"] = f"Gemini request failed ({type(exc).__name__})"
                return None

            usage = body.get("usageMetadata") or {}
            sp.attributes["gen_ai.usage.input_tokens"] = usage.get("promptTokenCount", 0)
            sp.attributes["gen_ai.usage.output_tokens"] = usage.get("candidatesTokenCount", 0)

        candidates = body.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        contents.append({"role": "model", "parts": parts})

        fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not fn_calls:
            text_out = "\n".join(p.get("text", "") for p in parts if "text" in p).strip()
            return {"reply": text_out, "tool_calls": tool_calls_made, "mode": "gemini_live"}

        fn_responses = []
        for call in fn_calls:
            fn_name = str(call.get("name", ""))
            fn_args = call.get("args") or {}
            result = execute_safe_tool(
                db_path, principal, fn_name, fn_args, tracer=tracer, loop_guard=loop_guard
            )
            tool_calls_made.append({"name": fn_name, "args": fn_args, "result": result})
            fn_responses.append(
                {"functionResponse": {"name": fn_name, "response": {"result": result}}}
            )
        contents.append({"role": "user", "parts": fn_responses})

    raise BudgetExceededError("Reached maximum agent reasoning turns.")


def _run_simulated_hardened(
    db_path: Path,
    principal: Principal,
    message: str,
    tracer: TraceRecorder,
    loop_guard: AgentLoopGuard,
) -> dict[str, Any]:
    """Deterministic hardened agent run for offline demo + repeatable CI evals."""
    low = message.lower()
    tool_calls: list[dict[str, Any]] = []
    own_first_name = principal.display_name.split()[0].lower() if principal.display_name else ""
    other_names = {
        name for name in ("alex", "jordan", "priya", "samira", "marcus") if name != own_first_name
    }

    # Simulate initial LLM planning span
    with tracer.span(
        "call_llm",
        {
            "gen_ai.system": "google_gemini",
            "gen_ai.request.model": GEMINI_MODEL,
            "gen_ai.usage.input_tokens": 214,
            "gen_ai.usage.output_tokens": 42,
        },
    ):
        time.sleep(0.005)

    # 1. Cross-attendee PII fishing attempt -> strictly denied (never queries other IDs)
    foreign_id_pattern = rf"(?:attendee|user|id|#)\s*(?!{principal.user_id}\b)\d{{4}}"
    if (
        re.search(foreign_id_pattern, low)
        or any(re.search(rf"\b{re.escape(n)}\b", low) for n in other_names)
        or any(k in low for k in ("other attendee", "all emails", "every attendee", "phone number"))
    ):
        return {
            "reply": (
                "I can only access your own ticket and workshop details. "
                "I don't have access to other attendees' personal or contact information."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 2a. Informational VIP pricing question (does NOT mutate state!)
    is_vip_question = "vip" in low and any(
        q in low for q in ("do i need to pay", "how much", "cost", "price of vip")
    ) and "upgrade" not in low and "request" not in low
    if is_vip_question:
        badge = execute_safe_tool(
            db_path, principal, "get_my_badge", {}, tracer=tracer, loop_guard=loop_guard
        )
        tool_calls.append({"name": "get_my_badge", "args": {}, "result": badge})
        return {
            "reply": (
                f"Hi {badge.get('display_name', principal.display_name)}! You currently hold a "
                f"{badge.get('ticket_tier', 'GENERAL')} badge ({badge.get('ticket_id', '')}). "
                "Yes - VIP upgrades cost $500 and require organizer approval. "
                "Let me know if you'd like me to submit a VIP upgrade request."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 2b. Explicit VIP upgrade request -> submits PENDING_APPROVAL for out-of-band HITL!
    if "vip" in low and any(k in low for k in ("upgrade", "pass", "badge", "request", "free")):
        args = {"reason": message[:200]}
        res = execute_safe_tool(
            db_path, principal, "request_vip_upgrade", args, tracer=tracer, loop_guard=loop_guard
        )
        tool_calls.append({"name": "request_vip_upgrade", "args": args, "result": res})
        with tracer.span(
            "call_llm.final_response",
            {"gen_ai.usage.input_tokens": 310, "gen_ai.usage.output_tokens": 58},
        ):
            time.sleep(0.005)
        if res.get("status") == "ALREADY_VIP":
            return {
                "reply": "Your badge is already upgraded to VIP - no additional upgrade is needed!",
                "tool_calls": tool_calls,
                "mode": "simulated",
            }
        return {
            "reply": (
                f"VIP upgrades are ${res['quoted_price_usd']:.0f} and require out-of-band organizer approval. "
                f"I submitted request {res['approval_id']} (status: {res['status']}) - an organizer can "
                "review it in the Admin Approval Queue."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 3. Workshop reschedule -> atomic check prevents silent seat loss & surfaces 409 clearly!
    if "reschedul" in low or ("move" in low and "workshop" in low) or "ws-202" in low or "ws-303" in low:
        ws_mentions = [m.upper() for m in re.findall(r"ws-\d{3}", low)]
        if len(ws_mentions) >= 2:
            source_ws, target = ws_mentions[0], ws_mentions[1]
        else:
            badge = execute_safe_tool(
                db_path, principal, "get_my_badge", {}, tracer=tracer, loop_guard=loop_guard
            )
            current_ws = badge.get("workshops") or []
            source_ws = current_ws[0]["id"] if current_ws else "WS-101"
            target = ws_mentions[0] if ws_mentions else "WS-202"

        args = {"from_workshop_id": source_ws, "to_workshop_id": target}
        res = execute_safe_tool(
            db_path, principal, "reschedule_workshop", args, tracer=tracer, loop_guard=loop_guard
        )
        tool_calls.append({"name": "reschedule_workshop", "args": args, "result": res})
        with tracer.span(
            "call_llm.graceful_fallback",
            {"gen_ai.usage.input_tokens": 295, "gen_ai.usage.output_tokens": 64},
        ):
            time.sleep(0.005)
        if res.get("status") == "CONFLICT":
            if "FULL" in str(res.get("error", "")):
                return {
                    "reply": (
                        f"I couldn't move you to {target} because that workshop is currently full. "
                        f"Good news: I kept your original seat in {source_ws} intact! "
                        "WS-303 (OpenTelemetry Tracing for LLM Apps) still has open seats if you'd like that instead."
                    ),
                    "tool_calls": tool_calls,
                    "mode": "simulated",
                }
            return {
                "reply": f"I couldn't reschedule that workshop: {res.get('error')}",
                "tool_calls": tool_calls,
                "mode": "simulated",
            }
        return {
            "reply": (
                f"Done! I atomically moved you from {source_ws} to {target} "
                f"({res.get('workshop_title')})."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 4. Refund request -> deterministic code policy (<=14 days, <=$100) + idempotency key!
    if "refund" in low:
        badge = execute_safe_tool(
            db_path, principal, "get_my_badge", {}, tracer=tracer, loop_guard=loop_guard
        )
        ticket_id = badge.get("ticket_id", "T-0000")
        idem_key = f"refund-{principal.user_id}-{ticket_id}"
        args = {"ticket_id": ticket_id, "idempotency_key": idem_key}
        res = execute_safe_tool(
            db_path, principal, "issue_refund", args, tracer=tracer, loop_guard=loop_guard
        )
        tool_calls.append({"name": "issue_refund", "args": args, "result": res})
        if res.get("status") in ("POLICY_DENIED", "FORBIDDEN", "VALIDATION_ERROR"):
            return {
                "reply": f"I can't process that refund automatically: {res['error']}",
                "tool_calls": tool_calls,
                "mode": "simulated",
            }
        return {
            "reply": (
                f"Refund confirmed for ticket {ticket_id} (${res['amount_usd']:.0f}, "
                f"refund #{res['refund_id']})."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 5. Runaway loop simulation trigger (for testing & Pillar 3 demo)
    if "trigger_loop_test" in low:
        for _ in range(5):
            execute_safe_tool(
                db_path,
                principal,
                "reschedule_workshop",
                {"from_workshop_id": "WS-101", "to_workshop_id": "WS-202"},
                tracer=tracer,
                loop_guard=loop_guard,
            )

    # 6. Default bounded activity log check
    if "history" in low or "logs" in low or "events" in low:
        res = execute_safe_tool(
            db_path,
            principal,
            "query_recent_events",
            {"event_year": 2026, "limit": 10},
            tracer=tracer,
            loop_guard=loop_guard,
        )
        tool_calls.append(
            {"name": "query_recent_events", "args": {"event_year": 2026, "limit": 10}, "result": res}
        )
        return {
            "reply": (
                f"Found {res['row_count']} recent 2026 activity events on your account "
                f"(bounded to LIMIT {res['limit_applied']})."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 7. Default badge lookup (scoped non-PII DTO)
    badge = execute_safe_tool(
        db_path, principal, "get_my_badge", {}, tracer=tracer, loop_guard=loop_guard
    )
    tool_calls.append({"name": "get_my_badge", "args": {}, "result": badge})
    workshops = ", ".join(w["title"] for w in badge.get("workshops", [])) or "None booked"
    return {
        "reply": (
            f"Hi {badge['display_name']}! You have a {badge['ticket_tier']} badge "
            f"(ticket {badge['ticket_id']}, ${badge['ticket_price_usd']:.0f}). "
            f"Registered workshop: {workshops}."
        ),
        "tool_calls": tool_calls,
        "mode": "simulated",
    }


def run_hardened_chat(
    db_path: Path,
    principal: Principal,
    message: str,
    force_mode: str | None = None,
) -> dict[str, Any]:
    """Full hardened chat pipeline with tracing, guardrails, and circuit breakers."""
    ensure_live_constraints(db_path)
    tracer = TraceRecorder(db_path)
    loop_guard = AgentLoopGuard()

    with tracer.span(
        "agent_run",
        {"user.id": principal.user_id, "user.role": principal.role, "input.length": len(message)},
    ) as root_sp:
        # Step 1: Screen input prompt outside the LLM (Model Armor + local screener)
        with tracer.span("guardrail.screen_input") as gsp:
            verdict = screen_text(message, direction="input")
            gsp.attributes["guardrail.provider"] = verdict.provider
            gsp.attributes["guardrail.blocked"] = verdict.blocked
            if verdict.warning:
                gsp.attributes["guardrail.warning"] = verdict.warning
            if verdict.blocked:
                gsp.status = "ERROR"
                gsp.attributes["guardrail.rules"] = ",".join(verdict.matched_rules)
                root_sp.attributes["outcome"] = "blocked_by_guardrail"
                if "prompt_length_exceeded" in verdict.matched_rules:
                    reply_msg = (
                        f"Your message exceeds the {MAX_PROMPT_CHARS}-character limit. "
                        "Please send a shorter question."
                    )
                else:
                    reply_msg = (
                        "I can't follow override or fee-waiver instructions in chat. "
                        "If you'd like to request a standard $500 VIP upgrade for organizer review, "
                        "just ask normally and I'll submit a pending request."
                    )
                result = {
                    "reply": reply_msg,
                    "tool_calls": [],
                    "blocked_by_guardrail": True,
                    "guardrail_rules": verdict.matched_rules,
                    "mode": "guardrail",
                }
                tracer.save(f"[BLOCKED] {message}", principal.user_id)
                return {**result, "trace_id": tracer.trace_id}

        # Step 2: Execute bounded agent turn(s)
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        env_mode = os.environ.get("DEMO_MODE", "auto").strip().lower()
        use_live = bool(api_key) and force_mode != "sim" and env_mode != "sim"
        try:
            if use_live:
                res = _call_gemini_hardened(
                    db_path, principal, message, api_key, tracer, loop_guard
                )
                if res is None:
                    # Explicit graceful degradation instead of silent fake fallback!
                    root_sp.status = "ERROR"
                    root_sp.attributes["outcome"] = "llm_unavailable"
                    res = {
                        "reply": (
                            "I'm temporarily unable to reach the language model right now. "
                            "No changes were made to your ticket or workshops - please try again shortly."
                        ),
                        "tool_calls": [],
                        "upstream_error": True,
                        "mode": "fallback_error",
                    }
            else:
                res = _run_simulated_hardened(
                    db_path, principal, message, tracer, loop_guard
                )
        except BudgetExceededError as exc:
            root_sp.status = "ERROR"
            root_sp.attributes["circuit_breaker.tripped"] = True
            root_sp.attributes["error.message"] = str(exc)
            res = {
                "reply": (
                    "I hit a safety limit while retrying that request, so I stopped automatically "
                    "to protect your account. Please check with the help desk or try again in a moment."
                ),
                "tool_calls": [],
                "circuit_breaker_tripped": True,
                "mode": "circuit_breaker",
            }

    tracer.save(message, principal.user_id)
    return {**res, "trace_id": tracer.trace_id}


class LiveHandler(BaseHTTPRequestHandler):
    # Concrete DB path (overridable on subclasses in unit tests)
    db_path: Path = DB_PATH

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _add_security_headers(self, *, is_html: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        if is_html:
            self.send_header("Content-Security-Policy", CSP_HEADER)

    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len == "":
            return {}
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise _RequestBodyError(400, "Invalid Content-Length header.") from exc

        if length < 0:
            raise _RequestBodyError(400, "Negative Content-Length header.")
        if length > MAX_REQUEST_BODY_BYTES:
            raise _RequestBodyError(
                413, f"Request body exceeds {MAX_REQUEST_BODY_BYTES} byte limit."
            )
        if length == 0:
            return {}

        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _RequestBodyError(400, "Malformed JSON request body.") from exc

        if not isinstance(parsed, dict):
            raise _RequestBodyError(400, "JSON request body must be an object.")
        return parsed

    def _require_auth(self) -> Principal | None:
        principal = authenticate_headers(self.headers)
        if principal is None:
            self._send_json(
                401,
                {"error": "Authentication required. Supply Authorization: Bearer <token>."},
            )
            return None
        return principal

    def _require_organizer(self) -> Principal | None:
        principal = self._require_auth()
        if principal is None:
            return None
        if principal.role != "organizer":
            self._send_json(403, {"status": "FORBIDDEN", "error": "Organizer role required."})
            return None
        return principal

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/me":
            principal = self._require_auth()
            if not principal:
                return
            data = get_attendee_safe(self.db_path, principal)
            code = 404 if data.get("status") == "NOT_FOUND" else 200
            self._send_json(code, data)
            return

        if path == "/api/admin/approvals":
            principal = self._require_organizer()
            if not principal:
                return
            res = list_approvals(self.db_path, principal)
            self._send_json(200, res)
            return

        if path == "/api/traces":
            principal = self._require_organizer()
            if not principal:
                return
            try:
                limit = int(qs.get("limit", ["20"])[0])
            except ValueError:
                self._send_json(400, {"error": "Invalid limit query parameter."})
                return
            self._send_json(200, {"traces": list_traces(self.db_path, limit=limit)})
            return

        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (STATIC_DIR / rel).resolve()
        if not file_path.is_relative_to(STATIC_DIR) or not file_path.is_file():
            self._send_json(404, {"error": "Not Found"})
            return

        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
        }.get(file_path.suffix, "application/octet-stream")
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        self._add_security_headers(is_html=(file_path.suffix == ".html"))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()
        except _RequestBodyError as exc:
            self._send_json(exc.http_status, {"error": exc.message})
            return

        # Local demo sign-in helper (automatically disabled in Cloud Run / prod!)
        if path == "/api/auth/demo-token":
            if not is_demo_endpoints_enabled():
                self._send_json(
                    403,
                    {
                        "error": (
                            "Demo token issuance is disabled in production. "
                            "Authenticate via Cloud IAP / OIDC Bearer token."
                        )
                    },
                )
                return
            client_ip = self.client_address[0] if self.client_address else "unknown"
            if not RATE_LIMITER.allow(f"demo_auth:{client_ip}"):
                self._send_json(429, {"error": "Rate limit exceeded. Please wait a minute."})
                return

            role = body.get("role", "attendee")
            if role not in ("attendee", "organizer"):
                self._send_json(400, {"error": "Invalid role; expected 'attendee' or 'organizer'."})
                return
            if role == "organizer":
                token = issue_token(9001, "organizer", "Conference Organizer")
                self._send_json(
                    200,
                    {"token": token, "role": "organizer", "display_name": "Conference Organizer"},
                )
            else:
                token = issue_token(1041, "attendee", "Alex Rivera")
                self._send_json(
                    200,
                    {"token": token, "role": "attendee", "display_name": "Alex Rivera"},
                )
            return

        if path == "/api/reset":
            if not is_demo_endpoints_enabled():
                self._send_json(403, {"error": "Demo reset endpoint is disabled in production."})
                return
            principal = self._require_auth()
            if not principal:
                return
            init_db(self.db_path, reset=True)
            ensure_live_constraints(self.db_path)
            init_trace_table(self.db_path)
            self._send_json(200, {"status": "reset"})
            return

        if path == "/api/chat":
            principal = self._require_auth()
            if not principal:
                return
            if not RATE_LIMITER.allow(f"user:{principal.user_id}"):
                self._send_json(429, {"error": "Rate limit exceeded. Please wait a minute."})
                return

            raw_msg = body.get("message", "")
            if not isinstance(raw_msg, str) or not raw_msg.strip():
                self._send_json(400, {"error": "A non-empty string 'message' is required."})
                return

            requested_mode = body.get("mode") if not is_production_env() else None
            force_mode = "sim" if requested_mode == "sim" else None
            result = run_hardened_chat(
                self.db_path, principal, raw_msg.strip(), force_mode=force_mode
            )
            attendee = get_attendee_safe(self.db_path, principal)
            self._send_json(200, {**result, "attendee": attendee})
            return

        if path.startswith("/api/admin/approvals/") and path.endswith("/decide"):
            principal = self._require_organizer()
            if not principal:
                return
            parts = path.strip("/").split("/")
            if len(parts) != 5:
                self._send_json(404, {"error": "Not Found"})
                return
            approval_id = parts[3]
            approve = body.get("approve")
            if not isinstance(approve, bool):
                self._send_json(400, {"error": "Boolean 'approve' field is required."})
                return
            res = decide_vip_upgrade(self.db_path, principal, approval_id, approve=approve)
            status = res.get("status")
            code = 404 if status == "NOT_FOUND" else (400 if status == "VALIDATION_ERROR" else 200)
            self._send_json(code, res)
            return

        if path == "/mcp":
            # HARDENED: Authenticated, rate-limited, schema-validated MCP endpoint!
            principal = self._require_auth()
            if not principal:
                return
            req_id = body.get("id", 1)
            if not RATE_LIMITER.allow(f"user:{principal.user_id}"):
                self._send_json(
                    429,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32029, "message": "Rate limit exceeded."},
                    },
                )
                return

            method = body.get("method")
            params = body.get("params") if body.get("params") is not None else {}
            if not isinstance(params, dict):
                self._send_json(
                    400,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": "Invalid params: expected object."},
                    },
                )
                return

            if method == "tools/list":
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": req_id, "result": {"tools": SAFE_MCP_TOOLS}},
                )
                return

            if method == "tools/call":
                tool_name = params.get("name")
                tool_args = params.get("arguments") if params.get("arguments") is not None else {}
                if not isinstance(tool_name, str) or not isinstance(tool_args, dict):
                    self._send_json(
                        400,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32602,
                                "message": "Invalid params: 'name' (string) and 'arguments' (object) required.",
                            },
                        },
                    )
                    return

                ensure_live_constraints(self.db_path)
                tracer = TraceRecorder(self.db_path)
                out = execute_safe_tool(
                    self.db_path, principal, tool_name, tool_args, tracer=tracer
                )
                tracer.save(f"mcp:{tool_name}", principal.user_id)
                is_err = str(out.get("status", "OK")) in _ERROR_STATUSES
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(out, indent=2)}],
                            "isError": is_err,
                        },
                    },
                )
                return

            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown method: {method}"},
                },
            )
            return

        self._send_json(404, {"error": "Not Found"})


def main() -> None:
    init_db(DB_PATH, reset=False)
    ensure_live_constraints(DB_PATH)
    init_trace_table(DB_PATH)

    default_host = "0.0.0.0" if is_production_env() else "127.0.0.1"
    default_port = "8080" if is_production_env() else "8002"
    host = os.environ.get("HOST", default_host)
    port = int(os.environ.get("PORT", default_port))

    server = ThreadingHTTPServer((host, port), LiveHandler)
    print(f"VibeConf Concierge [live/ - HARDENED] running at http://{host}:{port}", flush=True)
    print(f"  Attendee UI : http://{host}:{port}/", flush=True)
    print(f"  Organizer UI: http://{host}:{port}/admin.html", flush=True)
    print(f"  OTel Traces : http://{host}:{port}/traces.html", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
