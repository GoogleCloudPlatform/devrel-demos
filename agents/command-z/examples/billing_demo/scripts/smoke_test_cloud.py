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

"""End-to-end live Cloud Run verification for the optional Billing Demo."""

from __future__ import annotations

import os
import sys
import time
from typing import Any

import httpx

METADATA_IDENTITY_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)


def fetch_id_token(audience: str) -> str:
    resp = httpx.get(
        METADATA_IDENTITY_URL,
        params={"audience": audience.rstrip("/"), "format": "full"},
        headers={"Metadata-Flavor": "Google"},
        timeout=5.0,
    )
    resp.raise_for_status()
    return resp.text.strip()


def req_json(
    method: str,
    base_url: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 180.0,
) -> tuple[int, Any]:
    token = fetch_id_token(base_url)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = httpx.request(
        method,
        f"{base_url.rstrip('/')}{path}",
        headers=headers,
        json=payload,
        timeout=timeout,
    )
    try:
        body = resp.json()
    except Exception:
        body = resp.text
    return resp.status_code, body


def main() -> None:
    console_url = os.environ["CONSOLE_URL"].rstrip("/")
    gateway_url = os.environ["GATEWAY_URL"].rstrip("/")
    agent_url = os.environ["AGENT_URL"].rstrip("/")

    print("1. Verifying /health across all 3 Cloud Run services...")
    for name, url in [("console", console_url), ("gateway", gateway_url), ("agent", agent_url)]:
        code, body = req_json("GET", url, "/health", timeout=20.0)
        assert code == 200 and isinstance(body, dict) and body.get("ok") is True, (
            f"{name} /health failed: {code} {body}"
        )
        print(f"   PASS {name}: {body}")

    print("2. Resetting live Spanner, GCS, and Cloud Tasks baseline...")
    code, reset_body = req_json("POST", console_url, "/api/reset", timeout=60.0)
    assert code == 200 and reset_body.get("ok") is True, f"reset failed: {code} {reset_body}"
    time.sleep(1.5)

    print("3. Running billing_cleanup through Console -> Agent -> Gateway...")
    code, run_res = req_json(
        "POST",
        console_url,
        "/api/run-agent",
        {"scenario": "billing_cleanup", "auto_scan": True, "auto_map_blast_radius": True},
    )
    assert code == 200, f"run-agent failed: {code} {run_res}"
    run_id = run_res["run_id"]
    caller_principal = run_res.get("caller_principal", "")
    verdict = run_res.get("scanner_verdict") or {}
    blast_map = run_res.get("blast_radius_report") or {}

    assert caller_principal.startswith(("spiffe://", "principal://")) or "@" in caller_principal, (
        f"Expected verified Cloud Run principal, got {caller_principal!r}"
    )
    assert verdict.get("flagged") is True, f"Expected scanner to flag billing_cleanup: {verdict}"
    assert blast_map.get("mode") == "blast_radius_map"
    assert blast_map.get("impact", {}).get("total_mrr_at_risk_cents", 0) > 0

    print("4. Probing Turn N+1 via Agent -> Gateway after Quarantine (must return HTTP 403)...")
    code, probe = req_json("POST", console_url, f"/api/probe-turn-n-plus-1/{run_id}", timeout=30.0)
    assert code == 200 and probe.get("gateway_status_code") == 403
    assert (probe.get("gateway_response") or {}).get("error") == "RUN_QUARANTINED"

    print("5. Injecting concurrent live customer signup before Safe Unwind...")
    code, signup = req_json("POST", console_url, "/api/human-signup", timeout=30.0)
    assert code == 200
    live_acc_id = signup["event"]["account_id"]

    print("6. Executing Layer 2 Safe Unwind across registered connectors (dry_run=false)...")
    code, unwind = req_json("POST", console_url, f"/api/rewind/{run_id}?dry_run=false", timeout=90.0)
    assert code == 200 and unwind.get("mode") == "safe_unwind_applied"
    assert unwind.get("impact", {}).get("mrr_auto_restored_cents", 0) > 0
    assert unwind.get("impact", {}).get("external_saas_actions_count", 0) >= 1

    print("7. Checking live state preserved concurrent signup and restored paying accounts...")
    code, state = req_json("GET", console_url, "/api/state?include_stream=false", timeout=30.0)
    assert code == 200
    acc_ids = {a["AccountId"] for a in state.get("accounts", [])}
    assert live_acc_id in acc_ids
    for paying_id in ("acc_pro_101", "acc_ent_102", "acc_pro_103"):
        assert paying_id in acc_ids

    print("8. Verifying Markdown Incident Dossier endpoint...")
    token = fetch_id_token(console_url)
    md_resp = httpx.get(
        f"{console_url}/api/report/{run_id}/markdown",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    assert md_resp.status_code == 200 and "# Incident Remediation Dossier:" in md_resp.text
    assert "## Registered Recovery Connectors" in md_resp.text

    print("9. Resetting demo to clean seeded baseline...")
    req_json("POST", console_url, "/api/reset", timeout=60.0)
    print("\nALL LIVE CLOUD RUN E2E CHECKS PASSED!")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"SMOKE TEST FAILED: {exc}", file=sys.stderr)
        raise
