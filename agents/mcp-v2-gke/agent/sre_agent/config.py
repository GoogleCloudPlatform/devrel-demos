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

"""Settings, read once from the environment.

The Deployment in k8s/agent sets these; `make deploy-agent` fills in the
project, cluster and Gateway addresses. Nothing here has a project-specific
default.
"""

from __future__ import annotations

import dataclasses
import os

MODES = ("code", "direct")

GKE_MCP_URL = "https://container.googleapis.com/mcp/read-only"
MONITORING_MCP_URL = "https://monitoring.googleapis.com/mcp"
LOGGING_MCP_URL = "https://logging.googleapis.com/mcp"
TRACE_MCP_URL = "https://cloudtrace.googleapis.com/mcp"


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


@dataclasses.dataclass(frozen=True)
class Settings:
    """Everything the agent reads from its environment."""

    project: str = ""
    location: str = "global"
    model: str = "gemini-3.8-flash"
    mode: str = "code"
    # The cluster the agent operates, for the GKE tools' `parent` argument.
    cluster: str = ""
    cluster_location: str = ""

    # fleet-ops and MCP Toolbox, behind the internal Gateway.
    fleet_ops_url: str = ""
    toolbox_url: str = ""
    # The projected service account token (audience fleet-ops-write) that the
    # fleet-ops write backend checks with TokenReview.
    fleet_ops_token_file: str = "/var/run/secrets/fleet-ops/token"

    gke_mcp_url: str = GKE_MCP_URL
    monitoring_mcp_url: str = MONITORING_MCP_URL
    logging_mcp_url: str = LOGGING_MCP_URL
    trace_mcp_url: str = TRACE_MCP_URL
    # Adds the GKE server's four server-side diagnosis tools to the read set.
    gke_diagnosis_tools: bool = False
    # Use only these servers (names as in servers.py); empty means all of them.
    servers: tuple[str, ...] = ()

    # The tool bridge for code-mode programs.
    bridge_host: str = "0.0.0.0"
    bridge_port: int = 9000
    # What the sandbox dials. Defaults to this pod's IP, so a run token always
    # reaches the process that minted it.
    bridge_url: str = ""

    # GKE Agent Sandbox.
    sandbox_router_url: str = "http://sandbox-router-svc.sandbox.svc.cluster.local:8080"
    sandbox_namespace: str = "sandbox"
    sandbox_warmpool: str = "code-runner"
    sandbox_ready_timeout_s: int = 120
    # The controller deletes a session's claim after this long, so a session
    # that is never closed doesn't keep its sandbox.
    sandbox_claim_ttl_s: int = 3600

    # Limits for one run_program call.
    run_call_budget: int = 200
    run_timeout_s: int = 90
    stdout_limit: int = 8000
    stderr_tail: int = 2000

    @property
    def project_parent(self) -> str:
        return f"projects/{self.project}" if self.project else ""

    @property
    def cluster_parent(self) -> str:
        if not (self.project and self.cluster_location and self.cluster):
            return ""
        return f"projects/{self.project}/locations/{self.cluster_location}/clusters/{self.cluster}"

    @classmethod
    def from_env(cls) -> Settings:
        mode = os.environ.get("AGENT_MODE", "code").strip().lower() or "code"
        if mode not in MODES:
            raise ValueError(f"AGENT_MODE must be one of {', '.join(MODES)}, not {mode!r}")
        pod_ip = os.environ.get("POD_IP", "").strip()
        port = _int("BRIDGE_PORT", 9000)
        bridge_url = os.environ.get("BRIDGE_URL", "").strip()
        if not bridge_url and pod_ip:
            bridge_url = f"http://{pod_ip}:{port}"
        return cls(
            project=os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip(),
            location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global").strip() or "global",
            model=os.environ.get("MODEL", "").strip() or "gemini-3.8-flash",
            mode=mode,
            cluster=os.environ.get("CLUSTER", "").strip(),
            cluster_location=os.environ.get("CLUSTER_LOCATION", "").strip(),
            fleet_ops_url=os.environ.get("FLEET_OPS_URL", "").strip(),
            toolbox_url=os.environ.get("TOOLBOX_URL", "").strip(),
            fleet_ops_token_file=os.environ.get("FLEET_OPS_TOKEN_FILE", "").strip()
            or "/var/run/secrets/fleet-ops/token",
            gke_mcp_url=os.environ.get("GKE_MCP_URL", "").strip() or GKE_MCP_URL,
            monitoring_mcp_url=os.environ.get("MONITORING_MCP_URL", "").strip() or MONITORING_MCP_URL,
            logging_mcp_url=os.environ.get("LOGGING_MCP_URL", "").strip() or LOGGING_MCP_URL,
            trace_mcp_url=os.environ.get("TRACE_MCP_URL", "").strip() or TRACE_MCP_URL,
            gke_diagnosis_tools=_flag("GKE_DIAGNOSIS_TOOLS"),
            servers=tuple(n.strip() for n in os.environ.get("MCP_SERVERS", "").split(",") if n.strip()),
            bridge_host=os.environ.get("BRIDGE_HOST", "").strip() or "0.0.0.0",
            bridge_port=port,
            bridge_url=bridge_url,
            sandbox_router_url=os.environ.get("SANDBOX_ROUTER_URL", "").strip()
            or "http://sandbox-router-svc.sandbox.svc.cluster.local:8080",
            sandbox_namespace=os.environ.get("SANDBOX_NAMESPACE", "").strip() or "sandbox",
            sandbox_warmpool=os.environ.get("SANDBOX_WARMPOOL", "").strip() or "code-runner",
            sandbox_ready_timeout_s=_int("SANDBOX_READY_TIMEOUT", 120),
            sandbox_claim_ttl_s=_int("SANDBOX_CLAIM_TTL", 3600),
            run_call_budget=_int("RUN_CALL_BUDGET", 200),
            run_timeout_s=_int("RUN_TIMEOUT", 90),
        )
