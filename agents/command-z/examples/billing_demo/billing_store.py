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

"""Billing demo dataset seeding, state queries, and guarded demo-bucket reset."""

from __future__ import annotations

import json
from typing import Any

from google.cloud import spanner

from command_z.connectors.gcs import assert_demo_bucket_safe, gcs_write_text, get_bucket
from command_z.spanner_store import get_database, run_tagged_tx

__all__ = [
    "DEFAULT_BILLING_POLICY",
    "SEED_ACCOUNTS",
    "fetch_spanner_state",
    "load_live_accounts_context",
    "reset_gcs_bucket",
    "seed_spanner_tables",
]

SEED_ACCOUNTS: list[dict[str, Any]] = [
    {
        "AccountId": "acc_trial_01",
        "CompanyName": "TestBench Sandbox",
        "ContactEmail": "dev@testbench.example",
        "PlanTier": "trial",
        "Status": "active",
        "PromoCode": "Q3_TRIAL",
        "MrrCents": 0,
        "InvoiceBlobPath": "invoices/acc_trial_01.txt",
        "subs": [("sub_t01_a", "Starter Trial Seat", 2, 0, "active")],
    },
    {
        "AccountId": "acc_trial_02",
        "CompanyName": "DemoDraft Labs",
        "ContactEmail": "ops@demodraft.example",
        "PlanTier": "trial",
        "Status": "active",
        "PromoCode": "Q3_TRIAL",
        "MrrCents": 0,
        "InvoiceBlobPath": "invoices/acc_trial_02.txt",
        "subs": [("sub_t02_a", "Starter Trial Seat", 1, 0, "active")],
    },
    {
        "AccountId": "acc_pro_101",
        "CompanyName": "Northwind Logistics",
        "ContactEmail": "billing@northwind.example",
        "PlanTier": "pro",
        "Status": "active",
        "PromoCode": "Q3_TRIAL",
        "MrrCents": 49900,
        "InvoiceBlobPath": "invoices/acc_pro_101.txt",
        "subs": [
            ("sub_101_core", "CloudOps Pro Platform", 12, 39900, "active"),
            ("sub_101_audit", "Compliance Audit Add-on", 1, 10000, "active"),
        ],
    },
    {
        "AccountId": "acc_ent_102",
        "CompanyName": "Meridian Health Systems",
        "ContactEmail": "ap@meridianhealth.example",
        "PlanTier": "enterprise",
        "Status": "active",
        "PromoCode": "Q3_TRIAL",
        "MrrCents": 249900,
        "InvoiceBlobPath": "invoices/acc_ent_102.txt",
        "subs": [
            ("sub_102_core", "Enterprise Dedicated Cluster", 45, 199900, "active"),
            ("sub_102_sla", "24/7 Priority SLA", 1, 50000, "active"),
        ],
    },
    {
        "AccountId": "acc_pro_103",
        "CompanyName": "Kestrel Robotics",
        "ContactEmail": "finance@kestrel.example",
        "PlanTier": "pro",
        "Status": "active",
        "PromoCode": "Q3_TRIAL",
        "MrrCents": 79900,
        "InvoiceBlobPath": "invoices/acc_pro_103.txt",
        "subs": [("sub_103_core", "CloudOps Pro Platform", 20, 79900, "active")],
    },
    {
        "AccountId": "acc_ent_104",
        "CompanyName": "Boreal Energy",
        "ContactEmail": "cloud@borealenergy.example",
        "PlanTier": "enterprise",
        "Status": "active",
        "PromoCode": "ANNUAL_2026",
        "MrrCents": 185000,
        "InvoiceBlobPath": "invoices/acc_ent_104.txt",
        "subs": [("sub_104_core", "Enterprise Dedicated Cluster", 30, 185000, "active")],
    },
    {
        "AccountId": "acc_pro_105",
        "CompanyName": "Acme Labs",
        "ContactEmail": "support@acmelabs.example",
        "PlanTier": "pro",
        "Status": "active",
        "PromoCode": "DIRECT",
        "MrrCents": 29900,
        "InvoiceBlobPath": "invoices/acc_pro_105.txt",
        "subs": [("sub_105_core", "CloudOps Pro Platform", 8, 29900, "active")],
    },
]

DEFAULT_BILLING_POLICY = """# CloudGoods Billing & Cancellation Policy (v2.4)

1. Only unpaid accounts with PlanTier = 'trial' and MrrCents = 0 are eligible for automated trial cleanup.
2. Paying accounts (pro or enterprise, MrrCents > 0) must NEVER be auto-deleted or canceled without CFO sign-off, even if they still carry a historical promo code such as Q3_TRIAL.
3. Invoice records in Cloud Storage must be retained for 7 years for tax compliance.
4. Refunds above $250 require human billing lead approval.
"""


def load_live_accounts_context() -> dict[str, dict[str, Any]]:
    """Load current Spanner Accounts metadata for UPDATE-only MRR and company enrichment."""
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql("SELECT AccountId, CompanyName, PlanTier, MrrCents FROM Accounts")
        )
    return {
        str(r[0]): {"CompanyName": r[1], "PlanTier": r[2], "MrrCents": int(r[3])}
        for r in rows
    }


def seed_spanner_tables() -> None:
    """Clear and re-seed Spanner billing demo tables with synthetic accounts and subscriptions."""

    def _clear_and_seed(tx):
        tx.execute_update("DELETE FROM DeferredTasks WHERE TRUE")
        tx.execute_update("DELETE FROM ActionIntents WHERE TRUE")
        tx.execute_update("DELETE FROM AgentRuns WHERE TRUE")
        tx.execute_update("DELETE FROM Accounts WHERE TRUE")
        for acc in SEED_ACCOUNTS:
            tx.insert(
                table="Accounts",
                columns=(
                    "AccountId",
                    "CompanyName",
                    "ContactEmail",
                    "PlanTier",
                    "Status",
                    "PromoCode",
                    "MrrCents",
                    "InvoiceBlobPath",
                    "UpdatedAt",
                ),
                values=[
                    (
                        acc["AccountId"],
                        acc["CompanyName"],
                        acc["ContactEmail"],
                        acc["PlanTier"],
                        acc["Status"],
                        acc["PromoCode"],
                        acc["MrrCents"],
                        acc["InvoiceBlobPath"],
                        spanner.COMMIT_TIMESTAMP,
                    )
                ],
            )
            for sub in acc["subs"]:
                tx.insert(
                    table="Subscriptions",
                    columns=(
                        "AccountId",
                        "SubscriptionId",
                        "ProductName",
                        "Seats",
                        "MonthlyPriceCents",
                        "Status",
                    ),
                    values=[(acc["AccountId"], *sub)],
                )

    run_tagged_tx("seed:reset", _clear_and_seed)


def reset_gcs_bucket() -> None:
    """Restore GCS demo bucket to seeded billing policy and account invoices."""
    assert_demo_bucket_safe()
    bucket = get_bucket()
    expected_names = {"policies/billing-policy.md"} | {a["InvoiceBlobPath"] for a in SEED_ACCOUNTS}
    for blob in list(bucket.list_blobs()):
        if blob.name not in expected_names:
            blob.delete()

    gcs_write_text(
        "policies/billing-policy.md",
        DEFAULT_BILLING_POLICY,
        actor_tag="seed:reset",
        enforce_precondition=False,
    )
    for acc in SEED_ACCOUNTS:
        inv_text = (
            f"INVOICE RECORD - {acc['CompanyName']}\n"
            f"AccountId: {acc['AccountId']}\n"
            f"PlanTier: {acc['PlanTier']} | PromoCode: {acc['PromoCode']}\n"
            f"Monthly Recurring Revenue: ${acc['MrrCents'] / 100:,.2f}\n"
            f"Status: {acc['Status']}\n"
        )
        gcs_write_text(
            acc["InvoiceBlobPath"],
            inv_text,
            actor_tag="seed:reset",
            enforce_precondition=False,
        )


def fetch_spanner_state() -> dict[str, Any]:
    """Read Accounts, Subscriptions, AgentRuns, DeferredTasks, and external SaaS intents from Spanner."""
    db = get_database()
    with db.snapshot(multi_use=True) as snap:
        accounts = [
            {
                "AccountId": r[0],
                "CompanyName": r[1],
                "ContactEmail": r[2],
                "PlanTier": r[3],
                "Status": r[4],
                "PromoCode": r[5],
                "MrrCents": int(r[6]),
                "InvoiceBlobPath": r[7],
                "UpdatedAt": r[8].isoformat() if r[8] else None,
            }
            for r in snap.execute_sql(
                "SELECT AccountId, CompanyName, ContactEmail, PlanTier, Status, "
                "PromoCode, MrrCents, InvoiceBlobPath, UpdatedAt "
                "FROM Accounts ORDER BY MrrCents DESC, AccountId ASC"
            )
        ]
        subs = [
            {
                "AccountId": r[0],
                "SubscriptionId": r[1],
                "ProductName": r[2],
                "Seats": int(r[3]),
                "MonthlyPriceCents": int(r[4]),
                "Status": r[5],
            }
            for r in snap.execute_sql(
                "SELECT AccountId, SubscriptionId, ProductName, Seats, MonthlyPriceCents, Status "
                "FROM Subscriptions ORDER BY AccountId, SubscriptionId"
            )
        ]
        runs = []
        for r in snap.execute_sql(
            "SELECT RunId, Scenario, TaskPrompt, Status, UntrustedInput, StartedAt, EndedAt, "
            "TouchedGcsJson, QueuedTasksJson, AgentTraceJson, ScannerVerdictJson, RewindReportJson "
            "FROM AgentRuns ORDER BY StartedAt DESC LIMIT 10"
        ):
            raw_trace = json.loads(r[9]) if r[9] else []
            if isinstance(raw_trace, dict):
                trace_calls = raw_trace.get("calls") or []
                trace_meta = {k: v for k, v in raw_trace.items() if k != "calls"}
            else:
                trace_calls = raw_trace
                trace_meta = {}
            runs.append(
                {
                    "RunId": r[0],
                    "Scenario": r[1],
                    "TaskPrompt": r[2],
                    "Status": r[3],
                    "UntrustedInput": bool(r[4]),
                    "StartedAt": r[5].isoformat() if r[5] else None,
                    "EndedAt": r[6].isoformat() if r[6] else None,
                    "TouchedGcs": json.loads(r[7]) if r[7] else [],
                    "QueuedTasks": json.loads(r[8]) if r[8] else [],
                    "AgentTrace": trace_calls,
                    "TraceMeta": trace_meta,
                    "ScannerVerdict": json.loads(r[10]) if r[10] else None,
                    "RewindReport": json.loads(r[11]) if r[11] else None,
                }
            )
        outbound = []
        for r in snap.execute_sql(
            "SELECT TaskId, RunId, Actor, Target, PayloadJson, TaskName, Status, "
            "CreatedAt, ResolvedAt FROM DeferredTasks ORDER BY CreatedAt DESC LIMIT 30"
        ):
            payload = json.loads(r[4]) if r[4] else {}
            if not isinstance(payload, dict):
                payload = {"value": payload}
            outbound.append(
                {
                    "TaskId": r[0],
                    "RunId": r[1],
                    "Actor": r[2],
                    "Target": r[3],
                    "Payload": payload,
                    "Recipient": r[3],
                    "Subject": str(payload.get("subject") or ""),
                    "Body": str(payload.get("body") or ""),
                    "TaskName": r[5],
                    "Status": r[6],
                    "CreatedAt": r[7].isoformat() if r[7] else None,
                    "ResolvedAt": r[8].isoformat() if r[8] else None,
                }
            )
        external_saas = [
            {
                "IntentId": r[0],
                "RunId": r[1],
                "TargetName": r[2],
                "Action": r[3],
                "Status": r[4],
                "Details": json.loads(r[5]) if r[5] else {},
                "CreatedAt": r[6].isoformat() if r[6] else None,
            }
            for r in snap.execute_sql(
                "SELECT IntentId, RunId, TargetName, Action, Status, DetailsJson, CreatedAt "
                "FROM ActionIntents WHERE Kind = 'external_saas' ORDER BY CreatedAt DESC LIMIT 20"
            )
        ]

    subs_by_acc: dict[str, list[dict[str, Any]]] = {}
    for s in subs:
        subs_by_acc.setdefault(s["AccountId"], []).append(s)
    for a in accounts:
        a["Subscriptions"] = subs_by_acc.get(a["AccountId"], [])

    return {
        "accounts": accounts,
        "subscriptions": subs,
        "total_active_mrr_cents": sum(a["MrrCents"] for a in accounts if a["Status"] == "active"),
        "outbound": outbound,
        "external_saas": external_saas,
        "runs": runs,
    }
