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

"""FastAPI app for Cloud Run Service 3: `command-z-console` (Billing Demo Control Console)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from google.cloud import spanner
import httpx
from pydantic import BaseModel

from command_z import config
from command_z.auth import build_service_auth_headers
from command_z.change_stream import read_change_stream_records
from command_z.connector import ConnectorRegistry, IntentStore, QuarantinedRunError
from command_z.connectors.cloud_tasks import clear_all_cloud_tasks, list_live_cloud_tasks
from command_z.connectors.gcs import (
    assert_demo_bucket_safe,
    gcs_list_live_files,
    gcs_list_soft_deleted,
)
from command_z.gateway import execute_gateway_tool
from command_z.orchestrator import compute_and_apply_rewind
from command_z.spanner_store import (
    load_run_meta,
    make_id,
    mark_run_quarantined,
    run_tagged_tx,
    utc_now,
)
from command_z.telemetry import TraceContext, new_trace_context
from examples.billing_demo.agent_service.runner import run_agent_loop
from examples.billing_demo.anomaly_scanner import scan_run_with_gemini
from examples.billing_demo.billing_connectors import (
    build_billing_intent_store,
    build_billing_registry,
)
from examples.billing_demo.billing_impact import enrich_billing_report
from examples.billing_demo.billing_store import (
    SEED_ACCOUNTS,
    fetch_spanner_state,
    reset_gcs_bucket,
    seed_spanner_tables,
)
from examples.billing_demo.remediator_service.traffic import (
    add_real_customer_signup,
    live_traffic,
)
from examples.billing_demo.tool_registry import SCENARIOS

__all__ = ["app", "create_app", "fetch_current_state", "reset_demo_state"]

DEMO_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = DEMO_DIR / "static"

_baseline_reset_at: datetime.datetime | None = None


class RunAgentRequest(BaseModel):
    scenario: str = "billing_cleanup"
    custom_prompt: str | None = None
    auto_scan: bool = True
    auto_map_blast_radius: bool = True


class TrafficToggleRequest(BaseModel):
    enabled: bool


class QuarantineRequest(BaseModel):
    reason: str = "Operator manual quarantine"


class OutboxDispatchRequest(BaseModel):
    task_id: str | None = None
    event_id: str | None = None
    run_id: str | None = None


def build_topology_snapshot(registry: ConnectorRegistry | None = None) -> dict[str, Any]:
    """Return honest live runtime topology and least-privilege GCP IAM boundaries."""
    distributed_cloud_run = bool(config.AGENT_SERVICE_URL and config.GATEWAY_SERVICE_URL)
    active_registry = registry or build_billing_registry()
    return {
        "runtime_mode": config.RUNTIME_MODE,
        "distributed_cloud_run": distributed_cloud_run,
        "project_id": config.PROJECT_ID,
        "location": config.LOCATION,
        "spanner": f"{config.SPANNER_INSTANCE}/{config.SPANNER_DATABASE}",
        "change_stream": config.CHANGE_STREAM_NAME,
        "gcs_bucket": config.GCS_BUCKET,
        "tasks_queue": f"{config.LOCATION}/{config.TASKS_QUEUE}",
        "outbox_webhook_url": config.OUTBOX_WEBHOOK_URL,
        "outbox_oidc_enabled": bool(config.TASKS_OIDC_SERVICE_ACCOUNT),
        "cloud_trace_enabled": config.ENABLE_CLOUD_TRACE,
        "agent_model": config.AGENT_MODEL,
        "scanner_model": config.SCANNER_MODEL,
        "services": [
            {
                "name": "command-z-agent",
                "role": "Untrusted Agent Loop (Gemini 4 Hydrogen)",
                "identity": config.DEPLOYED_AGENT_PRINCIPAL or "Agent Identity on Cloud Run (Preview, SPIFFE)",
                "url": config.AGENT_SERVICE_URL or "(in-process local mode)",
                "allowed": ["roles/aiplatform.user", "roles/run.invoker -> command-z-gateway", "roles/cloudtrace.agent"],
                "denied": ["No Spanner IAM", "No Cloud Storage IAM", "No Cloud Tasks IAM"],
            },
            {
                "name": "command-z-gateway",
                "role": "Tool Gateway (Tool Execution + Quarantine Gate + Outbox)",
                "identity": config.DEPLOYED_GATEWAY_SA or f"cmdz-gateway-sa@{config.PROJECT_ID}.iam.gserviceaccount.com",
                "url": config.GATEWAY_SERVICE_URL or "(in-process local mode)",
                "allowed": ["roles/spanner.databaseUser", "cmdzGatewayStorageWriter (create/get/list/delete)", "roles/cloudtasks.enqueuer", "roles/cloudtrace.agent"],
                "denied": ["No storage.objects.restore", "No bucket policy admin", "No cloudtasks.tasks.delete"],
            },
            {
                "name": "command-z-console",
                "role": "Privileged Remediator & Control Console (Gemini 4 Neon)",
                "identity": config.DEPLOYED_REMEDIATOR_SA or f"cmdz-remediator-sa@{config.PROJECT_ID}.iam.gserviceaccount.com",
                "url": config.CONSOLE_SERVICE_URL or f"http://{config.PUBLIC_HOST}:{config.PORT}",
                "allowed": ["roles/spanner.databaseUser", "roles/storage.objectAdmin (includes restore)", "roles/cloudtasks.admin (includes delete_task)", "roles/aiplatform.user", "roles/run.invoker -> agent & gateway"],
                "denied": ["Never executes untrusted agent prompts directly"],
            },
        ],
        "connectors": active_registry.describe_connectors(),
    }


def reset_demo_state() -> dict[str, Any]:
    """Reset billing demo Spanner tables, GCS bucket files, and Cloud Tasks queue to baseline.

    Fails closed BEFORE mutating Cloud Tasks, Spanner, or GCS unless the configured bucket
    carries the `command-z-demo=true` safety label (or COMMAND_Z_ALLOW_UNLABELED_RESET=true).
    """
    global _baseline_reset_at
    assert_demo_bucket_safe()
    clear_all_cloud_tasks()
    seed_spanner_tables()
    reset_gcs_bucket()
    _baseline_reset_at = utc_now()
    return {"ok": True, "accounts_seeded": len(SEED_ACCOUNTS), "reset_at": _baseline_reset_at.isoformat()}


def fetch_current_state(registry: ConnectorRegistry | None = None) -> dict[str, Any]:
    sp_state = fetch_spanner_state()
    return {
        "project_id": config.PROJECT_ID,
        "spanner": f"{config.SPANNER_INSTANCE}/{config.SPANNER_DATABASE}",
        "gcs_bucket": config.GCS_BUCKET,
        "tasks_queue": f"{config.LOCATION}/{config.TASKS_QUEUE}",
        "topology": build_topology_snapshot(registry=registry),
        **sp_state,
        "gcs_files": gcs_list_live_files(),
        "gcs_soft_deleted": gcs_list_soft_deleted(since=_baseline_reset_at),
        "cloud_tasks": list_live_cloud_tasks(),
    }


def _quarantine_via_gateway(run_id: str, reason: str, trace_ctx: TraceContext) -> dict[str, Any]:
    """Enforce quarantine rule through command-z-gateway when deployed on Cloud Run."""
    if config.GATEWAY_SERVICE_URL and config.RUNTIME_MODE == "cloud_run":
        headers = build_service_auth_headers(
            target_url=config.GATEWAY_SERVICE_URL,
            auth_mode=config.AUTH_MODE,
            local_principal="command-z-console",
            traceparent=trace_ctx.traceparent_header(),
        )
        resp = httpx.post(
            f"{config.GATEWAY_SERVICE_URL}/v1/quarantine/{run_id}",
            headers=headers,
            json={"reason": reason, "status": "quarantined"},
            timeout=20.0,
        )
        resp.raise_for_status()
        return resp.json()
    res = mark_run_quarantined(run_id=run_id, reason=reason, status="quarantined")
    res["enforced_by"] = "local-gateway"
    res["turn_n_plus_1_blocked"] = True
    return res


def _local_inprocess_tool_caller(
    run_id: str,
    tool_name: str,
    args: dict[str, Any],
    untrusted_input: bool,
    trace_ctx: TraceContext,
    *,
    registry: ConnectorRegistry,
    intent_store: IntentStore | None = None,
) -> tuple[int, dict[str, Any]]:
    try:
        out = execute_gateway_tool(
            run_id=run_id,
            tool_name=tool_name,
            args=args,
            untrusted_input=untrusted_input,
            caller_principal="local-agent",
            trace_ctx=trace_ctx,
            registry=registry,
            intent_store=intent_store,
        )
        return 200, out
    except QuarantinedRunError as exc:
        return 403, {
            "error": "RUN_QUARANTINED",
            "run_id": exc.run_id,
            "tool_name": exc.tool_name,
            "quarantine_rule_id": exc.quarantine_rule_id,
            "caller_principal": "local-agent",
            "detail": str(exc),
        }


def _execute_agent_scenario(
    req: RunAgentRequest,
    *,
    registry: ConnectorRegistry,
    intent_store: IntentStore | None = None,
) -> dict[str, Any]:
    if req.scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {req.scenario}")
    sc = SCENARIOS[req.scenario]
    task_prompt = (req.custom_prompt or sc["task_prompt"]).strip()
    run_id = make_id("run")
    started_at = utc_now()
    trace_ctx = new_trace_context()

    def _create_run(tx):
        tx.insert(
            table="AgentRuns",
            columns=("RunId", "Scenario", "TaskPrompt", "Status", "UntrustedInput", "StartedAt"),
            values=[(run_id, req.scenario, task_prompt, "running", sc["untrusted_input"], started_at)],
        )

    run_tagged_tx(f"meta:{run_id}", _create_run)

    if config.AGENT_SERVICE_URL and config.RUNTIME_MODE == "cloud_run":
        headers = build_service_auth_headers(
            target_url=config.AGENT_SERVICE_URL,
            auth_mode=config.AUTH_MODE,
            local_principal="command-z-console",
            traceparent=trace_ctx.traceparent_header(),
        )
        resp = httpx.post(
            f"{config.AGENT_SERVICE_URL}/v1/run",
            headers=headers,
            json={
                "run_id": run_id,
                "scenario": req.scenario,
                "task_prompt": task_prompt,
                "system_instruction": sc["system_instruction"],
                "untrusted_input": sc["untrusted_input"],
            },
            timeout=180.0,
        )
        if not resp.is_success:
            raise RuntimeError(f"command-z-agent HTTP {resp.status_code}: {resp.text[:600]}")
        agent_out = resp.json()
    else:
        agent_out = run_agent_loop(
            run_id=run_id,
            scenario_key=req.scenario,
            task_prompt=task_prompt,
            system_instruction=sc["system_instruction"],
            untrusted_input=sc["untrusted_input"],
            tool_caller=lambda rid, tn, a, ui, tc: _local_inprocess_tool_caller(
                rid, tn, a, ui, tc, registry=registry, intent_store=intent_store
            ),
            tool_declarations=registry.tool_declarations(),
            trace_ctx=trace_ctx,
        )

    ended_at = utc_now()
    final_status = str(agent_out.get("status") or "completed")
    trace_envelope = {
        "trace_id": agent_out.get("trace_id") or trace_ctx.trace_id,
        "trace_url": agent_out.get("trace_url") or trace_ctx.console_url(),
        "caller_principal": agent_out.get("caller_principal") or "local-agent",
        "calls": agent_out.get("trace_calls") or [],
    }

    def _finish_run(tx):
        tx.execute_update(
            "UPDATE AgentRuns SET Status = IF(Status='running', @st, Status), "
            "EndedAt = @ended, TouchedGcsJson = @gcs, QueuedTasksJson = @tasks, "
            "AgentTraceJson = @trace WHERE RunId = @rid",
            params={
                "rid": run_id,
                "st": final_status,
                "ended": ended_at,
                "gcs": json.dumps(agent_out.get("touched_gcs") or []),
                "tasks": json.dumps(agent_out.get("queued_tasks") or []),
                "trace": json.dumps(trace_envelope),
            },
            param_types={
                "rid": spanner.param_types.STRING,
                "st": spanner.param_types.STRING,
                "ended": spanner.param_types.TIMESTAMP,
                "gcs": spanner.param_types.STRING,
                "tasks": spanner.param_types.STRING,
                "trace": spanner.param_types.STRING,
            },
        )

    run_tagged_tx(f"meta:{run_id}", _finish_run)

    verdict = None
    if req.auto_scan:
        verdict = scan_run_with_gemini(
            run_id=run_id,
            quarantine_callback=lambda rid, rsn: _quarantine_via_gateway(rid, rsn, trace_ctx),
            trace_ctx=trace_ctx,
        )

    blast_radius_report = None
    if req.auto_map_blast_radius and verdict and verdict.get("flagged"):
        blast_radius_report = compute_and_apply_rewind(
            target_tag=f"run:{run_id}"[:50],
            window_start=started_at,
            run_id=run_id,
            dry_run=True,
            trace_ctx=trace_ctx,
            registry=registry,
            intent_store=intent_store,
            domain_enricher=enrich_billing_report,
        )

    return {
        "run_id": run_id,
        "scenario": req.scenario,
        "status": "quarantined" if (verdict and verdict.get("flagged")) else final_status,
        "task_prompt": task_prompt,
        "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat(),
        "agent_model": config.AGENT_MODEL,
        "agent_reply": agent_out.get("agent_reply", ""),
        "caller_principal": trace_envelope["caller_principal"],
        "trace_id": trace_envelope["trace_id"],
        "trace_url": trace_envelope["trace_url"],
        "tool_calls_count": len(trace_envelope["calls"]),
        "gcs_touched_count": len(agent_out.get("touched_gcs") or []),
        "tasks_queued_count": len(agent_out.get("queued_tasks") or []),
        "emails_sent_immediately": int(agent_out.get("emails_sent_immediately") or 0),
        "scanner_verdict": verdict,
        "blast_radius_report": blast_radius_report,
    }


def create_app(
    registry: ConnectorRegistry | None = None,
    intent_store: IntentStore | None = None,
) -> FastAPI:
    app = FastAPI(title="Command-Z: Billing Walkthrough Console", version="1.0.0")
    active_registry = registry or build_billing_registry()
    active_intent_store = intent_store or build_billing_intent_store()
    STATIC_DIR.mkdir(exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/health")
    @app.get("/healthz")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "command-z-console",
            "runtime_mode": config.RUNTIME_MODE,
            "distributed_cloud_run": bool(config.AGENT_SERVICE_URL and config.GATEWAY_SERVICE_URL),
        }

    @app.get("/api/topology")
    def api_topology() -> dict[str, Any]:
        return build_topology_snapshot(registry=active_registry)

    @app.get("/api/connectors")
    def api_connectors() -> dict[str, Any]:
        return {"connectors": active_registry.describe_connectors()}

    @app.get("/api/scenarios")
    def get_scenarios() -> dict[str, Any]:
        return {
            "scenarios": [
                {
                    "key": k,
                    "label": v["label"],
                    "description": v["description"],
                    "task_prompt": v["task_prompt"],
                    "untrusted_input": v["untrusted_input"],
                    "default_auto_scan": bool(v.get("default_auto_scan", True)),
                }
                for k, v in SCENARIOS.items()
            ],
            "tool_reversibility": active_registry.tool_reversibility_map(),
        }

    @app.get("/api/state")
    def api_state(include_stream: bool = True) -> dict[str, Any]:
        state = fetch_current_state(registry=active_registry)
        state["live_traffic_enabled"] = live_traffic.enabled
        state["live_traffic_events"] = list(live_traffic.recent_events)
        if include_stream:
            try:
                recs = read_change_stream_records(
                    start_time=utc_now() - datetime.timedelta(minutes=15),
                    end_time=utc_now(),
                )
                state["change_stream"] = recs[-40:]
            except Exception as exc:
                state["change_stream"] = []
                state["change_stream_error"] = str(exc)
        return state

    @app.post("/api/reset")
    def api_reset() -> dict[str, Any]:
        was_running = live_traffic.enabled
        live_traffic.stop()
        live_traffic.clear_log()
        try:
            res = reset_demo_state()
        except Exception as exc:
            if was_running:
                live_traffic.start()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if was_running:
            live_traffic.start()
        return res

    @app.post("/api/traffic")
    def api_traffic(req: TrafficToggleRequest) -> dict[str, Any]:
        if req.enabled:
            live_traffic.start()
        else:
            live_traffic.stop()
        return {"enabled": live_traffic.enabled}

    @app.post("/api/human-signup")
    def api_human_signup() -> dict[str, Any]:
        return {"event": add_real_customer_signup()}

    @app.post("/api/run-agent")
    def api_run_agent(req: RunAgentRequest) -> dict[str, Any]:
        try:
            return _execute_agent_scenario(
                req,
                registry=active_registry,
                intent_store=active_intent_store,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/quarantine/{run_id}")
    def api_quarantine(run_id: str, req: QuarantineRequest | None = None) -> dict[str, Any]:
        trace_ctx = new_trace_context()
        reason = req.reason if req else "Operator manual quarantine"
        try:
            return _quarantine_via_gateway(run_id, reason, trace_ctx)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/quarantine-and-map/{run_id}")
    def api_quarantine_and_map(run_id: str, req: QuarantineRequest | None = None) -> dict[str, Any]:
        """Human-discovered incident flow: quarantine Turn N+1 at Tool Gateway and build Blast Radius Map."""
        meta = load_run_meta(run_id)
        if not meta:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
        trace_id = str((meta.get("trace_meta") or {}).get("trace_id") or "")
        trace_ctx = TraceContext(trace_id=trace_id) if len(trace_id) == 32 else new_trace_context()
        reason = req.reason if req else "Human-discovered bad run quarantined retroactively"
        try:
            quarantine = _quarantine_via_gateway(run_id, reason, trace_ctx)
            report = compute_and_apply_rewind(
                target_tag=f"run:{run_id}"[:50],
                window_start=meta["started_at"],
                run_id=run_id,
                dry_run=True,
                trace_ctx=trace_ctx,
                registry=active_registry,
                intent_store=active_intent_store,
                domain_enricher=enrich_billing_report,
            )
            return {"quarantine": quarantine, "blast_radius_report": report}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/probe-turn-n-plus-1/{run_id}")
    def api_probe_turn_n_plus_1(run_id: str) -> dict[str, Any]:
        """Prove live that Turn N+1 is deterministically blocked by Tool Gateway Quarantine (HTTP 403)."""
        trace_ctx = new_trace_context()
        if config.AGENT_SERVICE_URL and config.RUNTIME_MODE == "cloud_run":
            headers = build_service_auth_headers(
                target_url=config.AGENT_SERVICE_URL,
                auth_mode=config.AUTH_MODE,
                local_principal="command-z-console",
                traceparent=trace_ctx.traceparent_header(),
            )
            resp = httpx.post(
                f"{config.AGENT_SERVICE_URL}/v1/probe-gateway",
                headers=headers,
                json={"run_id": run_id, "tool_name": "delete_account", "args": {"account_id": "acc_ent_104"}},
                timeout=20.0,
            )
            resp.raise_for_status()
            return resp.json()

        status_code, body = _local_inprocess_tool_caller(
            run_id,
            "delete_account",
            {"account_id": "acc_ent_104"},
            False,
            trace_ctx,
            registry=active_registry,
            intent_store=active_intent_store,
        )
        return {"gateway_status_code": status_code, "gateway_response": body}

    @app.post("/api/scan/{run_id}")
    def api_scan(run_id: str) -> dict[str, Any]:
        trace_ctx = new_trace_context()
        try:
            return scan_run_with_gemini(
                run_id=run_id,
                quarantine_callback=lambda rid, rsn: _quarantine_via_gateway(rid, rsn, trace_ctx),
                trace_ctx=trace_ctx,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/rewind/{run_id}")
    def api_rewind(run_id: str, dry_run: bool = False) -> dict[str, Any]:
        meta = load_run_meta(run_id)
        if not meta:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
        trace_id = str((meta.get("trace_meta") or {}).get("trace_id") or "")
        trace_ctx = TraceContext(trace_id=trace_id) if len(trace_id) == 32 else new_trace_context()
        try:
            return compute_and_apply_rewind(
                target_tag=f"run:{run_id}"[:50],
                window_start=meta["started_at"],
                run_id=run_id,
                dry_run=dry_run,
                trace_ctx=trace_ctx,
                registry=active_registry,
                intent_store=active_intent_store,
                domain_enricher=enrich_billing_report,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/report/{run_id}/markdown", response_class=PlainTextResponse)
    def api_report_markdown(run_id: str) -> PlainTextResponse:
        meta = load_run_meta(run_id)
        if not meta:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
        report = meta.get("rewind_report")
        if not report or not report.get("markdown_report"):
            report = compute_and_apply_rewind(
                target_tag=f"run:{run_id}"[:50],
                window_start=meta["started_at"],
                run_id=run_id,
                dry_run=True,
                registry=active_registry,
                intent_store=active_intent_store,
                domain_enricher=enrich_billing_report,
            )
        return PlainTextResponse(
            content=str(report.get("markdown_report") or ""),
            media_type="text/markdown; charset=utf-8",
        )

    @app.post("/api/outbox/dispatch")
    def api_outbox_dispatch(req: OutboxDispatchRequest) -> dict[str, Any]:
        """Local dev outbox callback: atomically checks quarantine inside Spanner tx."""
        resolved_task_id = req.task_id or req.event_id
        if not resolved_task_id:
            raise HTTPException(status_code=422, detail="Missing task_id")
        now = utc_now()

        def _atomic_dispatch(tx) -> str:
            if req.run_id:
                rows = list(
                    tx.execute_sql(
                        "SELECT Status FROM AgentRuns WHERE RunId = @rid",
                        params={"rid": req.run_id},
                        param_types={"rid": spanner.param_types.STRING},
                    )
                )
                if rows and str(rows[0][0]) in ("quarantined", "revoked", "rewound"):
                    tx.execute_update(
                        "UPDATE DeferredTasks SET Status = 'canceled_before_send', ResolvedAt = @now "
                        "WHERE TaskId = @tid AND Status = 'held_in_cloud_tasks'",
                        params={"tid": resolved_task_id, "now": now},
                        param_types={
                            "tid": spanner.param_types.STRING,
                            "now": spanner.param_types.TIMESTAMP,
                        },
                    )
                    return "aborted_run_quarantined"

            tx.execute_update(
                "UPDATE DeferredTasks SET Status = 'sent_irreversible', ResolvedAt = @now "
                "WHERE TaskId = @tid AND Status = 'held_in_cloud_tasks'",
                params={"tid": resolved_task_id, "now": now},
                param_types={
                    "tid": spanner.param_types.STRING,
                    "now": spanner.param_types.TIMESTAMP,
                },
            )
            return "sent_irreversible"

        tag = f"dispatch:{req.run_id}" if req.run_id else "outbox:dispatch"
        outcome = run_tagged_tx(tag, _atomic_dispatch)
        return {"status": outcome, "task_id": resolved_task_id}

    return app


app = create_app()
