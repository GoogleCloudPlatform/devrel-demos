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

"""Offline unit tests for the optional `examples/billing_demo` walkthrough."""

from __future__ import annotations

import datetime
from typing import Any

from fastapi.testclient import TestClient
import pytest

from command_z import config
from command_z.auth import IdentityVerifier
from command_z.connector import (
    ConnectorRegistry,
    ConnectorRewindOutcome,
    InMemoryIntentStore,
    QuarantinedRunError,
    RewindCapability,
)
from command_z.connectors import gcs as gcs_mod
from command_z.connectors.rest_compensating import CompensatingRestConnector
from command_z.orchestrator import orchestrate_connector_rewind
from command_z.report import build_remediation_report
from command_z.spanner_planner import plan_unit_rewinds
from examples.billing_demo.billing_connectors import BILLING_SCHEMA, build_billing_registry
from examples.billing_demo.billing_impact import enrich_billing_report
from examples.billing_demo.gateway_service import app as gateway_app_module
from examples.billing_demo.gateway_service.app import create_app as create_gateway_app
from examples.billing_demo.remediator_service import app as console_app_module
from examples.billing_demo.remediator_service.app import create_app as create_console_app
from examples.billing_demo.tool_registry import SCENARIOS, get_tool_metadata


def test_billing_registry_declares_capabilities_and_gateway_lists_them() -> None:
    registry = build_billing_registry()
    described = registry.describe_connectors()
    ids = [c["connector_id"] for c in described]
    assert ids == ["spanner", "cloud_storage", "cloud_tasks_outbox", "stripe_billing"]

    caps = {c["connector_id"]: c["capability"] for c in described}
    assert caps["spanner"] == "conflict_safe_unwind"
    assert caps["cloud_storage"] == "conflict_safe_unwind"
    assert caps["cloud_tasks_outbox"] == "deferred_cancel"
    assert caps["stripe_billing"] == "audit_only"

    client = TestClient(create_gateway_app(verifier=IdentityVerifier(auth_mode="local"), registry=registry))
    resp = client.get("/v1/connectors")
    assert resp.status_code == 200
    assert [c["connector_id"] for c in resp.json()["connectors"]] == ids


def test_billing_gateway_health_quarantine_and_outbox_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_gateway_app(verifier=IdentityVerifier(auth_mode="local")))
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["iam_boundary"] == "execution_only_no_gcs_restore_no_task_delete"

    def _raise_quarantined(**kwargs: Any) -> dict[str, Any]:
        raise QuarantinedRunError(run_id=kwargs["run_id"], tool_name=kwargs["tool_name"])

    monkeypatch.setattr(gateway_app_module, "execute_gateway_tool", _raise_quarantined)
    blocked = client.post(
        "/v1/tools/execute",
        json={"run_id": "run-abc", "tool_name": "delete_account", "args": {"account_id": "acc_1"}},
        headers={"X-Demo-Principal": "agent-runner"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"] == "RUN_QUARANTINED"

    monkeypatch.setattr(config, "ALLOWED_ADMIN_PRINCIPALS", "")
    monkeypatch.setattr(
        gateway_app_module,
        "mark_run_quarantined",
        lambda *, run_id, reason, status: {
            "run_id": run_id,
            "status": status,
            "reason": reason,
            "quarantine_rule_id": f"gateway-quarantine-{run_id}",
        },
    )
    monkeypatch.setattr(gateway_app_module, "emit_span", lambda **_kw: {"exported": False})
    qresp = client.post(
        "/v1/quarantine/run-xyz",
        json={"reason": "anomalous delete burst", "status": "quarantined"},
        headers={"X-Demo-Principal": "anomaly-scanner"},
    )
    assert qresp.status_code == 200
    assert qresp.json()["turn_n_plus_1_blocked"] is True

    executed: list[str] = []

    class _FakeTx:
        def execute_sql(self, sql: str, params: dict[str, Any], param_types: Any = None):
            return [("quarantined",)] if params.get("rid") == "run-quar" else [("active",)]

        def execute_update(self, sql: str, params: dict[str, Any], param_types: Any = None) -> int:
            executed.append(sql)
            return 1

    monkeypatch.setattr(config, "ALLOWED_TASKS_PRINCIPALS", "")
    monkeypatch.setattr(gateway_app_module, "run_tagged_tx", lambda _tag, fn: fn(_FakeTx()))
    dresp = client.post(
        "/v1/outbox/dispatch",
        json={"task_id": "tsk-99", "run_id": "run-quar"},
        headers={"X-Demo-Principal": "cloud-tasks-oidc"},
    )
    assert dresp.status_code == 200
    assert dresp.json()["status"] == "aborted_run_quarantined"
    assert dresp.json()["task_id"] == "tsk-99"
    assert any("DeferredTasks" in s and "canceled_before_send" in s for s in executed)

    # Backward-compatible legacy event_id payload still dispatches cleanly
    dresp_legacy = client.post(
        "/v1/outbox/dispatch",
        json={"event_id": "ev-legacy", "run_id": "run-active"},
        headers={"X-Demo-Principal": "cloud-tasks-oidc"},
    )
    assert dresp_legacy.status_code == 200
    assert dresp_legacy.json()["status"] == "sent_irreversible"
    assert dresp_legacy.json()["task_id"] == "ev-legacy"


def test_billing_gateway_oidc_fails_closed_when_allowlist_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "ALLOWED_AGENT_PRINCIPALS", "")
    verifier = IdentityVerifier(
        auth_mode="oidc",
        oidc_audience="https://gateway.run.app",
        allowed_principals="",
        token_verifier=lambda _tok, _aud: {"email": "some-sa@proj.iam.gserviceaccount.com"},
    )
    client = TestClient(create_gateway_app(verifier=verifier))
    resp = client.post(
        "/v1/tools/execute",
        json={"run_id": "run-1", "tool_name": "list_accounts", "args": {}},
        headers={"Authorization": "Bearer valid.jwt.token"},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["reason_code"] == "ALLOWLIST_NOT_CONFIGURED"


def test_billing_impact_enricher_computes_mrr_and_stripe_refunds() -> None:
    spanner_outcome = ConnectorRewindOutcome(
        connector_id="spanner",
        display_name="Spanner (Accounts + Subscriptions)",
        capability=RewindCapability.CONFLICT_SAFE_UNWIND,
        rewound_items=[
            {
                "table": "Accounts",
                "keys": {"AccountId": "acc_pro_1"},
                "restored_values": {"CompanyName": "Northwind", "PlanTier": "pro", "MrrCents": 49900},
                "rewind_applied": "WOULD_INSERT",
                "agent_did": "DELETE",
            },
            {
                "table": "Subscriptions",
                "keys": {"AccountId": "acc_pro_1", "SubscriptionId": "sub_1"},
                "restored_values": {"MonthlyPriceCents": 49900},
                "rewind_applied": "WOULD_INSERT",
                "agent_did": "DELETE",
            },
        ],
        conflicts=[
            {
                "table": "AccountUnit",
                "unit_id": "acc_ent_2",
                "keys": {"AccountId": "acc_ent_2"},
                "pre_run_values": {"MrrCents": 249900},
                "reason": "Concurrent human write detected.",
            }
        ],
        metadata={
            "account_context": {
                "acc_pro_1": {"CompanyName": "Northwind", "PlanTier": "pro", "MrrCents": 49900},
            }
        },
    )
    stripe_outcome = ConnectorRewindOutcome(
        connector_id="stripe_billing",
        display_name="Stripe Billing (External SaaS - Audit Only)",
        capability=RewindCapability.AUDIT_ONLY,
        irreversible_items=[
            {
                "item_id": "external:stripe:refund:re_mock_1234",
                "kind": "external_saas",
                "provider": "Stripe Billing (Mock External SaaS)",
                "refund_id": "re_mock_1234",
                "account_id": "acc_ent_2",
                "amount_cents": 20000,
                "status": "settled_irreversible",
                "note": "Re-invoice acc_ent_2.",
            }
        ],
    )
    report = build_remediation_report(
        run_id="run-bill-1",
        target_tag="run:run-bill-1",
        rewind_tag="rewind:run-bill-1",
        dry_run=True,
        elapsed_ms=30,
        connector_outcomes=[spanner_outcome, stripe_outcome],
        domain_enricher=enrich_billing_report,
    )
    assert report["impact"]["total_mrr_at_risk_cents"] == 299800
    assert report["impact"]["mrr_auto_restored_cents"] == 49900
    assert report["impact"]["mrr_held_for_human_cents"] == 249900
    assert report["impact"]["external_refunds_settled_cents"] == 20000
    assert "| Paying MRR At Risk | $2,998.00/mo |" in report["markdown_report"]
    assert "re_mock_1234" in report["markdown_report"]
    assert "RollbackMemory" in report["markdown_report"]


def test_billing_schema_plans_account_unit_conflicts_and_tool_registry_metadata() -> None:
    meta = get_tool_metadata("issue_stripe_refund")
    assert meta["reversibility"] == "irreversible_external_saas"
    assert SCENARIOS["delayed_human_discovery"]["default_auto_scan"] is False

    records = [
        {
            "table_name": "Accounts",
            "mod_type": "DELETE",
            "transaction_tag": "run:b1",
            "commit_timestamp": "2026-12-13T00:01:00Z",
            "server_transaction_id": "tx-1",
            "record_sequence": "0001",
            "column_types": [],
            "mods": [{"keys": {"AccountId": "acc_101"}, "old_values": {"MrrCents": 49900}, "new_values": {}}],
        },
        {
            "table_name": "Accounts",
            "mod_type": "INSERT",
            "transaction_tag": "human:portal",
            "commit_timestamp": "2026-12-13T00:01:10Z",
            "server_transaction_id": "tx-2",
            "record_sequence": "0001",
            "column_types": [],
            "mods": [{"keys": {"AccountId": "acc_101"}, "old_values": {}, "new_values": {"MrrCents": 99900}}],
        },
    ]
    unit_ops, conflicts, _live, _ct = plan_unit_rewinds(records, target_tag="run:b1", schema=BILLING_SCHEMA)
    assert unit_ops == {}
    assert len(conflicts) == 1
    assert conflicts[0]["table"] == "AccountUnit"


def test_custom_connector_flows_end_to_end_through_billing_gateway_and_console() -> None:
    tickets = {"tkt-50": {"status": "open", "etag": "v1"}}
    custom = CompensatingRestConnector(
        connector_id="ticketing_rest",
        display_name="Ticketing REST",
        tool_name="update_support_ticket",
        fetch_fn=lambda rid: dict(tickets[rid]),
        mutate_fn=lambda rid, upd: (tickets[rid].update({**upd, "etag": "v2"}), dict(tickets[rid]))[1],
        compensate_fn=lambda rid, pre, _e: (tickets.__setitem__(rid, {**pre, "etag": "v3"}), dict(tickets[rid]))[1],
    )
    registry = ConnectorRegistry([custom])
    store = InMemoryIntentStore()

    gw_client = TestClient(
        create_gateway_app(
            verifier=IdentityVerifier(auth_mode="local"),
            registry=registry,
            intent_store=store,
            quarantine_checker=lambda _rid: False,
        )
    )
    meta = gw_client.get("/v1/tools/metadata").json()
    assert [d["name"] for d in meta["declarations"][0]["functionDeclarations"]] == ["update_support_ticket"]

    exec_resp = gw_client.post(
        "/v1/tools/execute",
        json={"run_id": "run-e2e", "tool_name": "update_support_ticket", "args": {"resource_id": "tkt-50", "updates": {"status": "closed"}}},
        headers={"X-Demo-Principal": "agent-1"},
    )
    assert exec_resp.status_code == 200
    assert tickets["tkt-50"]["status"] == "closed"

    console_client = TestClient(create_console_app(registry=registry, intent_store=store))
    assert [c["connector_id"] for c in console_client.get("/api/connectors").json()["connectors"]] == ["ticketing_rest"]

    unwound = orchestrate_connector_rewind(
        registry=registry,
        intent_store=store,
        target_tag="run:run-e2e",
        window_start=datetime.datetime.now(datetime.timezone.utc),
        run_id="run-e2e",
        dry_run=False,
        domain_enricher=enrich_billing_report,
    )
    assert tickets["tkt-50"]["status"] == "open"
    assert unwound["impact"]["compensating_actions_count"] == 1


def test_reset_demo_state_refuses_unlabeled_bucket_before_touching_tasks_or_spanner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []

    class _FakeBucket:
        name = "prod-customer-bucket"
        labels: dict[str, str] = {}

        def reload(self) -> None:
            called.append("bucket.reload")

    monkeypatch.setattr(config, "ALLOW_UNLABELED_RESET", False)
    monkeypatch.setattr(gcs_mod, "get_bucket", lambda _name=None: _FakeBucket())
    monkeypatch.setattr(console_app_module, "clear_all_cloud_tasks", lambda: called.append("clear_tasks"))
    monkeypatch.setattr(console_app_module, "seed_spanner_tables", lambda: called.append("seed_spanner"))
    monkeypatch.setattr(console_app_module, "reset_gcs_bucket", lambda: called.append("reset_gcs"))

    with pytest.raises(RuntimeError, match="command-z-demo=true"):
        console_app_module.reset_demo_state()

    assert called == ["bucket.reload"]
