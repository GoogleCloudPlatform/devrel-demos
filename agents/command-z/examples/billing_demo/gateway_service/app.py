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

"""FastAPI app for Cloud Run Service 2: `command-z-gateway` (Execution SA, no restore/cancel IAM)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from google.cloud import spanner
from pydantic import BaseModel, Field

from command_z import config
from command_z.auth import CallerIdentity, IdentityError, IdentityVerifier
from command_z.connector import ConnectorRegistry, IntentStore, QuarantinedRunError
from command_z.gateway import execute_gateway_tool
from command_z.spanner_store import mark_run_quarantined, run_tagged_tx, utc_now
from command_z.telemetry import emit_span, parse_traceparent
from examples.billing_demo.billing_connectors import build_billing_registry

__all__ = ["app", "create_app"]


class ToolExecuteRequest(BaseModel):
    run_id: str
    tool_name: str
    args: dict[str, Any] = Field(default_factory=dict)
    untrusted_input: bool = False


class QuarantineRequest(BaseModel):
    reason: str = "Anomaly quarantine triggered"
    status: str = "quarantined"


class OutboxDispatchRequest(BaseModel):
    task_id: str | None = None
    event_id: str | None = None
    run_id: str | None = None
    target: str | None = None
    payload: dict[str, Any] | None = None


def create_app(
    verifier: IdentityVerifier | None = None,
    registry: ConnectorRegistry | None = None,
    intent_store: IntentStore | None = None,
    quarantine_checker: Any = None,
) -> FastAPI:
    app = FastAPI(title="Command-Z Tool Gateway (Billing Demo)", version="1.0.0")
    active_registry = registry or build_billing_registry()
    id_verifier = verifier or IdentityVerifier(
        auth_mode=config.AUTH_MODE,
        oidc_audience=config.OIDC_AUDIENCE,
        allowed_principals="",
        trust_cloud_run_iam=config.TRUST_CLOUD_RUN_IAM,
    )

    def _require_caller(request: Request, allowed_override: str = "") -> CallerIdentity:
        try:
            return id_verifier.verify(
                request.headers,
                allowed_override=allowed_override or None,
                require_allowlist_in_oidc=True,
            )
        except IdentityError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"reason_code": exc.reason_code, "message": exc.detail},
            ) from exc

    @app.get("/health")
    @app.get("/healthz")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "command-z-gateway",
            "runtime_mode": config.RUNTIME_MODE,
            "auth_mode": id_verifier.auth_mode,
            "iam_boundary": "execution_only_no_gcs_restore_no_task_delete",
        }

    @app.get("/v1/tools/metadata")
    def tools_metadata() -> dict[str, Any]:
        return {
            "reversibility_registry": active_registry.tool_reversibility_map(),
            "declarations": active_registry.tool_declarations(),
            "connectors": active_registry.describe_connectors(),
        }

    @app.get("/v1/connectors")
    def list_connectors() -> dict[str, Any]:
        return {"connectors": active_registry.describe_connectors()}

    @app.post("/v1/tools/execute")
    def v1_tools_execute(req: ToolExecuteRequest, request: Request) -> JSONResponse:
        caller = _require_caller(request, allowed_override=config.ALLOWED_AGENT_PRINCIPALS)
        trace_ctx = parse_traceparent(request.headers.get("traceparent"))
        try:
            out = execute_gateway_tool(
                run_id=req.run_id,
                tool_name=req.tool_name,
                args=req.args,
                untrusted_input=req.untrusted_input,
                caller_principal=caller.principal,
                trace_ctx=trace_ctx,
                registry=active_registry,
                intent_store=intent_store,
                quarantine_checker=quarantine_checker,
            )
            return JSONResponse(status_code=200, content=out)
        except QuarantinedRunError as exc:
            return JSONResponse(
                status_code=403,
                content={
                    "error": "RUN_QUARANTINED",
                    "run_id": exc.run_id,
                    "tool_name": exc.tool_name,
                    "quarantine_rule_id": exc.quarantine_rule_id,
                    "caller_principal": caller.principal,
                    "detail": str(exc),
                },
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/v1/quarantine/{run_id}")
    def v1_quarantine(run_id: str, req: QuarantineRequest, request: Request) -> dict[str, Any]:
        caller = _require_caller(request, allowed_override=config.ALLOWED_ADMIN_PRINCIPALS)
        trace_ctx = parse_traceparent(request.headers.get("traceparent"))
        t_start = utc_now()
        res = mark_run_quarantined(run_id=run_id, reason=req.reason, status=req.status)
        t_end = utc_now()
        emit_span(
            ctx=trace_ctx,
            display_name="command_z.gateway.quarantine",
            start_time=t_start,
            end_time=t_end,
            attributes={
                "command_z.run_id": run_id,
                "command_z.quarantine_rule_id": res["quarantine_rule_id"],
                "command_z.caller_principal": caller.principal,
            },
        )
        res["enforced_by"] = "command-z-gateway"
        res["caller_principal"] = caller.principal
        res["turn_n_plus_1_blocked"] = True
        return res

    @app.post("/v1/outbox/dispatch")
    def v1_outbox_dispatch(req: OutboxDispatchRequest, request: Request) -> dict[str, Any]:
        """Cloud Tasks OIDC send-time callback: re-checks quarantine atomically inside Spanner tx."""
        caller = _require_caller(request, allowed_override=config.ALLOWED_TASKS_PRINCIPALS)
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
        return {
            "status": outcome,
            "task_id": resolved_task_id,
            "caller_principal": caller.principal,
        }

    return app


app = create_app()
