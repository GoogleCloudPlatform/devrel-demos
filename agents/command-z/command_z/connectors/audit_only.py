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

"""Cloud-agnostic AUDIT_ONLY connector for irreversible external SaaS APIs.

Zero cloud SDK imports. Wraps any external action that cannot be safely auto-reversed
(settled payments, webhooks, SMS/email sends, physical dispatches) by persisting a
write-ahead intent before execution and surfacing exact receipts + reconciliation
instructions in Bucket 3 of the Incident Remediation Dossier.
"""

from __future__ import annotations

from typing import Any, Callable

from command_z.connector import (
    ConnectorRewindOutcome,
    RewindCapability,
    RewindContext,
    ToolCallContext,
    ToolSpec,
)

__all__ = ["AuditOnlyConnector"]

AuditExecuteFn = Callable[[dict[str, Any], ToolCallContext], dict[str, Any]]
ReceiptMapperFn = Callable[[dict[str, Any]], dict[str, Any]]


class AuditOnlyConnector:
    """Honest AUDIT_ONLY connector for irreversible third-party SaaS or MCP tools."""

    capability = RewindCapability.AUDIT_ONLY

    def __init__(
        self,
        *,
        connector_id: str,
        display_name: str,
        tool_spec: ToolSpec,
        execute_fn: AuditExecuteFn,
        intent_kind: str | None = None,
        provider_name: str | None = None,
        receipt_mapper: ReceiptMapperFn | None = None,
        description: str | None = None,
    ) -> None:
        self.connector_id = connector_id
        self.display_name = display_name
        self.description = description or (
            "Records write-ahead intents before irreversible external API calls and surfaces "
            "exact receipts plus manual reconciliation steps in Bucket 3."
        )
        self._tool_spec = tool_spec
        self._execute_fn = execute_fn
        self._intent_kind = intent_kind or f"audit_only:{connector_id}"
        self._provider_name = provider_name or display_name
        self._receipt_mapper = receipt_mapper

    def tool_specs(self) -> list[ToolSpec]:
        return [self._tool_spec]

    def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> dict[str, Any]:
        if tool_name != self._tool_spec.name:
            raise ValueError(f"Unsupported tool '{tool_name}' for connector '{self.connector_id}'")

        target_hint = str(args.get("resource_id") or args.get("account_id") or tool_name)
        intent_id = None
        if ctx.intent_store is not None:
            intent_id = ctx.intent_store.log_intent(
                run_id=ctx.run_id,
                kind=self._intent_kind,
                target_name=f"{self.connector_id}:{target_hint}",
                action=tool_name,
                details={
                    "provider": self._provider_name,
                    "request_args": dict(args),
                },
            )

        try:
            receipt = dict(self._execute_fn(args, ctx))
        except Exception as exc:
            if intent_id and ctx.intent_store is not None:
                ctx.intent_store.confirm_intent(
                    intent_id=intent_id,
                    run_id=ctx.run_id,
                    status="FAILED",
                    details={
                        "provider": self._provider_name,
                        "request_args": dict(args),
                        "error": str(exc),
                    },
                )
            raise

        receipt.setdefault("provider", self._provider_name)
        target_name = str(
            receipt.get("target_name")
            or receipt.get("receipt_id")
            or receipt.get("refund_id")
            or receipt.get("resource_id")
            or f"{self.connector_id}:{target_hint}"
        )
        if intent_id and ctx.intent_store is not None:
            ctx.intent_store.confirm_intent(
                intent_id=intent_id,
                run_id=ctx.run_id,
                status="COMMITTED",
                target_name=target_name,
                details=receipt,
            )
            receipt.setdefault("intent_id", intent_id)
        return receipt

    def map_blast_radius(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._collect_audit_items(ctx)

    def apply_unwind(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        # AUDIT_ONLY connectors never mutate external systems during unwind.
        return self._collect_audit_items(ctx)

    def _collect_audit_items(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        irreversible: list[dict[str, Any]] = []
        if ctx.run_id and ctx.intent_store is not None:
            for it in ctx.intent_store.load_intents(ctx.run_id, kind=self._intent_kind):
                if it["status"] not in ("COMMITTED", "PENDING"):
                    continue
                if self._receipt_mapper is not None:
                    item = dict(self._receipt_mapper(it))
                    item.setdefault("connector_id", self.connector_id)
                    irreversible.append(item)
                    continue
                det = it.get("details") or {}
                provider = str(det.get("provider") or self._provider_name)
                resource_id = str(
                    det.get("receipt_id")
                    or det.get("resource_id")
                    or it["target_name"]
                )
                status = "settled_irreversible" if it["status"] == "COMMITTED" else "pending_outcome_unknown"
                note = str(
                    det.get("manual_remediation")
                    or (
                        "Write-ahead intent remained PENDING; verify live external state manually."
                        if it["status"] == "PENDING"
                        else "External irreversible action cannot be auto-rewound; verify and reconcile externally."
                    )
                )
                irreversible.append(
                    {
                        "item_id": f"audit:{self.connector_id}:{it['target_name']}",
                        "connector_id": self.connector_id,
                        "kind": self._intent_kind,
                        "provider": provider,
                        "action": it["action"],
                        "resource_id": resource_id,
                        "status": status,
                        "note": note,
                    }
                )
        return ConnectorRewindOutcome(
            connector_id=self.connector_id,
            display_name=self.display_name,
            capability=self.capability,
            irreversible_items=irreversible,
        )
