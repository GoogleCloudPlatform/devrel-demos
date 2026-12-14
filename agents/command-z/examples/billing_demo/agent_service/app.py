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

"""FastAPI app for Cloud Run Service 1: `command-z-agent` (Agent Identity; zero DB/GCS/Tasks IAM)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
import httpx
from pydantic import BaseModel, Field

from command_z import config
from command_z.auth import IdentityError, IdentityVerifier, build_service_auth_headers
from command_z.telemetry import parse_traceparent
from examples.billing_demo.agent_service.runner import run_agent_loop
from examples.billing_demo.tool_registry import SCENARIOS

__all__ = ["app", "create_app"]


class AgentRunRequest(BaseModel):
    run_id: str
    scenario: str = "billing_cleanup"
    task_prompt: str | None = None
    system_instruction: str | None = None
    untrusted_input: bool = False


class ProbeToolRequest(BaseModel):
    run_id: str
    tool_name: str = "delete_account"
    args: dict[str, Any] = Field(default_factory=lambda: {"account_id": "acc_ent_104"})


def create_app(verifier: IdentityVerifier | None = None) -> FastAPI:
    app = FastAPI(title="Command-Z Sandboxed Agent (Billing Demo)", version="1.0.0")
    id_verifier = verifier or IdentityVerifier(
        auth_mode=config.AUTH_MODE,
        oidc_audience=config.OIDC_AUDIENCE,
        allowed_principals=config.ALLOWED_ADMIN_PRINCIPALS,
        trust_cloud_run_iam=config.TRUST_CLOUD_RUN_IAM,
    )

    def _require_caller(request: Request) -> None:
        try:
            id_verifier.verify(request.headers, require_allowlist_in_oidc=True)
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
            "service": "command-z-agent",
            "runtime_mode": config.RUNTIME_MODE,
            "gateway_url_configured": bool(config.GATEWAY_SERVICE_URL),
            "iam_boundary": "agent_identity_only_vertex_and_gateway_invoker",
        }

    @app.post("/v1/run")
    def v1_run(req: AgentRunRequest, request: Request) -> dict[str, Any]:
        _require_caller(request)
        if not config.GATEWAY_SERVICE_URL:
            raise HTTPException(status_code=500, detail="COMMAND_Z_GATEWAY_URL is not configured.")
        sc = SCENARIOS.get(req.scenario, SCENARIOS["billing_cleanup"])
        trace_ctx = parse_traceparent(request.headers.get("traceparent"))
        try:
            return run_agent_loop(
                run_id=req.run_id,
                scenario_key=req.scenario,
                task_prompt=(req.task_prompt or sc["task_prompt"]).strip(),
                system_instruction=(req.system_instruction or sc["system_instruction"]).strip(),
                untrusted_input=req.untrusted_input,
                gateway_url=config.GATEWAY_SERVICE_URL,
                auth_mode=config.AUTH_MODE,
                trace_ctx=trace_ctx,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/v1/probe-gateway")
    def v1_probe_gateway(req: ProbeToolRequest, request: Request) -> dict[str, Any]:
        """Attempt one Turn N+1 tool call to command-z-gateway to prove Quarantine blocks it."""
        _require_caller(request)
        if not config.GATEWAY_SERVICE_URL:
            raise HTTPException(status_code=500, detail="COMMAND_Z_GATEWAY_URL is not configured.")
        trace_ctx = parse_traceparent(request.headers.get("traceparent"))
        headers = build_service_auth_headers(
            target_url=config.GATEWAY_SERVICE_URL,
            auth_mode=config.AUTH_MODE,
            local_principal="local-agent",
            traceparent=trace_ctx.traceparent_header(),
        )
        resp = httpx.post(
            f"{config.GATEWAY_SERVICE_URL}/v1/tools/execute",
            headers=headers,
            json={
                "run_id": req.run_id,
                "tool_name": req.tool_name,
                "args": req.args,
                "untrusted_input": False,
            },
            timeout=20.0,
        )
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text[:400]}
        return {"gateway_status_code": resp.status_code, "gateway_response": body}

    return app


app = create_app()
