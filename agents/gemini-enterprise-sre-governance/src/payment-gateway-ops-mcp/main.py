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

import os
import statistics
import time
from typing import Any
from urllib.parse import urlsplit

import google.auth
import google.auth.exceptions
import google.auth.transport.requests
import google.oauth2.id_token
import httpx
from fastmcp import FastMCP

mcp = FastMCP("Payment Gateway Ops MCP")

PROJECT_ID = os.getenv("GCP_PROJECT_ID", "").strip()
REGION = os.getenv("GCP_REGION", "us-central1")
SERVICE_NAME = os.getenv("TARGET_SERVICE_NAME", "pay-gw-prod")
TARGET_SERVICE_URL = os.getenv("TARGET_SERVICE_URL", "")
GOLDEN_REVISION = os.getenv("GOLDEN_REVISION", "pay-gw-prod-healthy")
EXPECTED_APPROVAL_TOKEN = os.getenv("ROLLBACK_APPROVAL_TOKEN", "APPROVE-RB-PAY-418")


def _get_gcp_access_token() -> str:
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    auth_req = google.auth.transport.requests.Request()
    creds.refresh(auth_req)
    return str(creds.token)


def _get_id_token_headers(target_url: str) -> dict[str, str]:
    parsed = urlsplit(target_url)
    if parsed.scheme != "https" or not parsed.netloc:
        return {}
    audience = f"{parsed.scheme}://{parsed.netloc}"
    try:
        auth_req = google.auth.transport.requests.Request()
        token = google.oauth2.id_token.fetch_id_token(auth_req, audience)
        return {"Authorization": f"Bearer {token}"}
    except (google.auth.exceptions.GoogleAuthError, OSError):
        return {}


def _probe_target_service(service_url: str, samples: int = 8) -> dict[str, Any]:
    if not service_url:
        return {"status": "UNCONFIGURED", "error": "TARGET_SERVICE_URL environment variable is not set."}
    headers = _get_id_token_headers(service_url)
    latencies: list[float] = []
    status_counts: dict[str, int] = {}
    revisions_hit: dict[str, int] = {}
    with httpx.Client(timeout=5.0) as client:
        for _ in range(samples):
            t0 = time.perf_counter()
            try:
                resp = client.get(f"{service_url.rstrip('/')}/health", headers=headers)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                latencies.append(elapsed_ms)
                code = str(resp.status_code)
                status_counts[code] = status_counts.get(code, 0) + 1
                rev = "unknown"
                if resp.headers.get("content-type", "").startswith("application/json"):
                    try:
                        payload = resp.json()
                        if isinstance(payload, dict):
                            rev = str(payload.get("revision", "unknown"))
                    except ValueError:
                        pass
                revisions_hit[rev] = revisions_hit.get(rev, 0) + 1
            except httpx.RequestError:
                status_counts["error"] = status_counts.get("error", 0) + 1
                revisions_hit["unknown"] = revisions_hit.get("unknown", 0) + 1

    errors = sum(v for k, v in status_counts.items() if not k.startswith("2"))
    error_rate_pct = round((errors / samples) * 100.0, 1)
    p50 = round(statistics.median(latencies), 1) if latencies else 0.0
    p99 = round(max(latencies), 1) if latencies else 0.0
    return {
        "service": SERVICE_NAME,
        "region": REGION,
        "probes_sent": samples,
        "error_rate_pct": error_rate_pct,
        "p50_latency_ms": p50,
        "p99_latency_ms": p99,
        "status_counts": status_counts,
        "revisions_hit": revisions_hit,
        "slo_gate_p99_ms": 180,
        "slo_status": "PASS_HEALTHY" if error_rate_pct == 0.0 and p99 < 180 else "FAIL_DEGRADED",
    }


@mcp.tool(
    description=(
        "Read-only check of pay-gw-prod live HTTP health, error rate, p99 latency, and revision traffic distribution "
        "against the RB-PAY-418 <180ms SLO gate."
    ),
    annotations={"readOnlyHint": True},
)
def get_pay_gw_health_and_latency() -> dict[str, Any]:
    return _probe_target_service(TARGET_SERVICE_URL)


@mcp.tool(
    description=(
        "DESTRUCTIVE / PRODUCTION MUTATION (requires HITL approval): Executes Runbook RB-PAY-418 by shifting 100% "
        "of live Cloud Run traffic on pay-gw-prod back to the golden healthy revision, then verifies recovery."
    ),
    annotations={"readOnlyHint": False, "destructiveHint": True},
)
def execute_rollback_rb_pay_418(approval_token: str, target_revision: str = "") -> dict[str, Any]:
    if approval_token.strip() != EXPECTED_APPROVAL_TOKEN:
        return {
            "status": "REJECTED",
            "reason": "Invalid or missing HITL approval token. No production traffic was modified.",
        }
    if not PROJECT_ID or PROJECT_ID == "<YOUR_PROJECT_ID>":
        return {
            "status": "UNCONFIGURED",
            "error": "GCP_PROJECT_ID environment variable must be set to a valid Google Cloud Project ID.",
        }
    revision = target_revision.strip() or GOLDEN_REVISION
    url = (
        f"https://run.googleapis.com/v2/projects/{PROJECT_ID}/locations/{REGION}"
        f"/services/{SERVICE_NAME}?updateMask=traffic"
    )
    payload = {
        "traffic": [
            {
                "type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION",
                "revision": revision,
                "percent": 100,
            }
        ]
    }
    token = _get_gcp_access_token()
    with httpx.Client(timeout=30.0) as client:
        resp = client.patch(url, headers={"Authorization": f"Bearer {token}"}, json=payload)
        resp.raise_for_status()
    return {
        "status": "ROLLBACK_EXECUTED",
        "service": SERVICE_NAME,
        "region": REGION,
        "active_revision": revision,
        "traffic_percent": 100,
        "post_rollback_probe": _probe_target_service(TARGET_SERVICE_URL, samples=5),
    }


app = mcp.http_app(path="/mcp")
