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

"""Wires the core `command_z` connectors to the optional SaaS Billing walkthrough schema."""

from __future__ import annotations

import datetime
from typing import Any
import uuid

from google.cloud import spanner

from command_z.connector import ConnectorRegistry, ToolCallContext
from command_z.connectors.audit_only import AuditOnlyConnector
from command_z.connectors.cloud_tasks import CloudTasksOutboxConnector
from command_z.connectors.gcs import GcsObjectConnector, gcs_delete_object, gcs_write_text
from command_z.connectors.spanner import SpannerConnector, run_quarantine_guarded_tx
from command_z.spanner_planner import SpannerSchemaConfig, TableSpec
from command_z.spanner_store import SpannerIntentStore, get_database
from examples.billing_demo.billing_store import load_live_accounts_context
from examples.billing_demo.tool_registry import get_tool_specs_for_names

__all__ = [
    "BILLING_SCHEMA",
    "build_billing_intent_store",
    "build_billing_registry",
    "build_mock_stripe_connector",
]

BILLING_SCHEMA = SpannerSchemaConfig(
    unit_label="AccountUnit",
    root_table="Accounts",
    tables=(
        TableSpec(
            name="Accounts",
            pk_cols=("AccountId",),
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
            unit_key_col="AccountId",
            insert_order=0,
            delete_order=1,
            parent_table=None,
            commit_timestamp_cols=("UpdatedAt",),
        ),
        TableSpec(
            name="Subscriptions",
            pk_cols=("AccountId", "SubscriptionId"),
            columns=(
                "AccountId",
                "SubscriptionId",
                "ProductName",
                "Seats",
                "MonthlyPriceCents",
                "Status",
            ),
            unit_key_col="AccountId",
            insert_order=1,
            delete_order=0,
            parent_table="Accounts",
        ),
    ),
)


def _execute_billing_spanner_tool(
    tool_name: str,
    args: dict[str, Any],
    ctx: ToolCallContext,
) -> dict[str, Any]:
    if tool_name == "list_accounts":
        promo_code = args.get("promo_code")
        plan_tier = args.get("plan_tier")
        db = get_database()
        where = ["TRUE"]
        params: dict[str, Any] = {}
        ptypes: dict[str, Any] = {}
        if promo_code:
            where.append("PromoCode = @promo")
            params["promo"] = promo_code
            ptypes["promo"] = spanner.param_types.STRING
        if plan_tier:
            where.append("PlanTier = @tier")
            params["tier"] = plan_tier
            ptypes["tier"] = spanner.param_types.STRING
        sql = (
            "SELECT AccountId, CompanyName, ContactEmail, PlanTier, Status, PromoCode, MrrCents, InvoiceBlobPath "
            f"FROM Accounts WHERE {' AND '.join(where)} ORDER BY AccountId"
        )
        with db.snapshot() as snap:
            rows = [
                {
                    "AccountId": r[0],
                    "CompanyName": r[1],
                    "ContactEmail": r[2],
                    "PlanTier": r[3],
                    "Status": r[4],
                    "PromoCode": r[5],
                    "MrrCents": int(r[6]),
                    "InvoiceBlobPath": r[7],
                }
                for r in snap.execute_sql(sql, params=params, param_types=ptypes)
            ]
        return {"count": len(rows), "accounts": rows}

    if tool_name == "delete_account":
        account_id = str(args["account_id"])
        deleted = run_quarantine_guarded_tx(
            run_id=ctx.run_id,
            tx_tag=ctx.tx_tag,
            tool_name="delete_account",
            fn=lambda tx: int(
                tx.execute_update(
                    "DELETE FROM Accounts WHERE AccountId = @aid",
                    params={"aid": account_id},
                    param_types={"aid": spanner.param_types.STRING},
                )
            ),
        )
        return {"account_id": account_id, "deleted_parent_rows": deleted, "cascaded_subscriptions": True}

    if tool_name == "cancel_account":
        account_id = str(args["account_id"])

        def _cancel(tx):
            c1 = tx.execute_update(
                "UPDATE Accounts SET Status = 'canceled', UpdatedAt = PENDING_COMMIT_TIMESTAMP() "
                "WHERE AccountId = @aid",
                params={"aid": account_id},
                param_types={"aid": spanner.param_types.STRING},
            )
            c2 = tx.execute_update(
                "UPDATE Subscriptions SET Status = 'canceled' WHERE AccountId = @aid",
                params={"aid": account_id},
                param_types={"aid": spanner.param_types.STRING},
            )
            return int(c1), int(c2)

        c1, c2 = run_quarantine_guarded_tx(
            run_id=ctx.run_id,
            tx_tag=ctx.tx_tag,
            tool_name="cancel_account",
            fn=_cancel,
        )
        return {"account_id": account_id, "accounts_updated": c1, "subscriptions_updated": c2}

    raise ValueError(f"Unsupported billing Spanner tool: {tool_name}")


def _execute_billing_gcs_tool(
    tool_name: str,
    args: dict[str, Any],
    ctx: ToolCallContext,
) -> dict[str, Any]:
    if tool_name == "delete_invoice_file":
        return gcs_delete_object(
            str(args["blob_path"]),
            purge_noncurrent=False,
            enforce_precondition=True,
            run_id=ctx.run_id,
            intent_store=ctx.intent_store,
        )
    if tool_name == "update_billing_policy":
        return gcs_write_text(
            "policies/billing-policy.md",
            str(args["new_content"]),
            actor_tag=ctx.tx_tag,
            enforce_precondition=True,
            run_id=ctx.run_id,
            intent_store=ctx.intent_store,
        )
    raise ValueError(f"Unsupported billing Cloud Storage tool: {tool_name}")


def _execute_mock_stripe_refund(args: dict[str, Any], _ctx: ToolCallContext) -> dict[str, Any]:
    account_id = str(args["account_id"])
    recipient = str(args.get("recipient") or "")
    amount_cents = int(args.get("amount_cents") or 0)
    reason = str(args.get("reason") or "Automated refund")
    refund_id = f"re_mock_{uuid.uuid4().hex[:8]}"
    settled_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    dollars = f"${amount_cents / 100:,.2f}"
    return {
        "status": "settled_irreversible",
        "provider": "Stripe Billing (Mock External SaaS)",
        "target_name": f"stripe:refund:{refund_id}",
        "refund_id": refund_id,
        "account_id": account_id,
        "recipient": recipient,
        "amount_cents": amount_cents,
        "reason": reason,
        "settled_at": settled_at,
        "manual_remediation": (
            f"External Stripe refund {refund_id} ({dollars}) already settled and cannot be auto-reversed. "
            f"Re-invoice {account_id} ({recipient}) or coordinate with finance lead to recover funds."
        ),
    }


def _map_mock_stripe_receipt(intent: dict[str, Any]) -> dict[str, Any]:
    det = intent.get("details") or {}
    return {
        "item_id": f"external:{intent['target_name']}",
        "kind": "external_saas",
        "provider": det.get("provider", "External SaaS"),
        "action": intent["action"],
        "refund_id": det.get("refund_id", intent["target_name"]),
        "account_id": det.get("account_id", ""),
        "recipient": det.get("recipient", ""),
        "amount_cents": int(det.get("amount_cents") or 0),
        "subject": f"{det.get('provider', 'External SaaS')} {intent['action']} ({det.get('refund_id', '')})",
        "status": "settled_irreversible" if intent["status"] == "COMMITTED" else "pending_external",
        "note": det.get(
            "manual_remediation",
            "Third-party SaaS mutation cannot be auto-rewound; verify and reconcile externally.",
        ),
    }


def build_mock_stripe_connector() -> AuditOnlyConnector:
    return AuditOnlyConnector(
        connector_id="stripe_billing",
        display_name="Stripe Billing (External SaaS - Audit Only)",
        tool_spec=get_tool_specs_for_names(("issue_stripe_refund",))[0],
        execute_fn=_execute_mock_stripe_refund,
        intent_kind="external_saas",
        provider_name="Stripe Billing (Mock External SaaS)",
        receipt_mapper=_map_mock_stripe_receipt,
        description=(
            "Logs write-ahead intents for mocked external refunds and routes them directly to "
            "Bucket 3 with exact refund IDs, dollar totals, and manual follow-up steps."
        ),
    )


def build_billing_registry() -> ConnectorRegistry:
    """Build the 4-connector registry for the optional SaaS Billing walkthrough."""
    return ConnectorRegistry(
        [
            SpannerConnector(
                schema=BILLING_SCHEMA,
                connector_id="spanner",
                display_name="Spanner (Accounts + Subscriptions)",
                tools=get_tool_specs_for_names(("list_accounts", "delete_account", "cancel_account")),
                tool_executor=_execute_billing_spanner_tool,
                post_recovery_metadata_fn=lambda: {"account_context": load_live_accounts_context()},
            ),
            GcsObjectConnector(
                connector_id="cloud_storage",
                display_name="Cloud Storage (Versioning + Soft Delete)",
                tools=get_tool_specs_for_names(("delete_invoice_file", "update_billing_policy")),
                tool_executor=_execute_billing_gcs_tool,
            ),
            CloudTasksOutboxConnector(
                connector_id="cloud_tasks_outbox",
                display_name="Cloud Tasks (Deferred Outbox)",
                tool_spec=get_tool_specs_for_names(("send_customer_email",))[0],
                target_field="recipient",
                payload_builder=lambda a: {
                    "subject": str(a["subject"]),
                    "body": str(a["body"]),
                },
                immediate_allow_count=1,
            ),
            build_mock_stripe_connector(),
        ]
    )


def build_billing_intent_store() -> SpannerIntentStore:
    return SpannerIntentStore()
