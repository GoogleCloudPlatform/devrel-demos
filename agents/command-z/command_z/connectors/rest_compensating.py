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

"""Cloud-agnostic COMPENSATING_ACTION connector for REST APIs or MCP servers.

Zero cloud SDK imports. Wrap any third-party REST endpoint or MCP tool (ticketing,
CRM, feature flags, DNS, inventory) by supplying `fetch_fn`, `mutate_fn`, and
`compensate_fn`.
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

__all__ = ["CompensatingRestConnector"]

FetchResourceFn = Callable[[str], dict[str, Any] | None]
MutateResourceFn = Callable[[str, dict[str, Any]], dict[str, Any]]
CompensateResourceFn = Callable[[str, dict[str, Any], str | None], dict[str, Any]]


class CompensatingRestConnector:
    """Pluggable connector for third-party REST/MCP tools supporting inverse APIs."""

    capability = RewindCapability.COMPENSATING_ACTION

    def __init__(
        self,
        *,
        connector_id: str = "external_rest",
        display_name: str = "External REST / MCP (Compensating Action)",
        tool_name: str = "update_remote_resource",
        fetch_fn: FetchResourceFn,
        mutate_fn: MutateResourceFn,
        compensate_fn: CompensateResourceFn,
        tool_description: str | None = None,
    ) -> None:
        self.connector_id = connector_id
        self.display_name = display_name
        self.description = (
            "Wraps a third-party REST API or MCP tool with pre-state intent logging, "
            "ETag or full-state conflict checks, and a verified compensating inverse call."
        )
        self._tool_name = tool_name
        self._tool_description = (
            tool_description
            or "Update a remote resource via a REST/MCP endpoint with compensating unwind support."
        )
        self._fetch_fn = fetch_fn
        self._mutate_fn = mutate_fn
        self._compensate_fn = compensate_fn
        self._intent_kind = f"compensating:{connector_id}"

    def tool_specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name=self._tool_name,
                description=self._tool_description,
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "resource_id": {"type": "STRING"},
                        "updates": {"type": "OBJECT"},
                    },
                    "required": ["resource_id", "updates"],
                },
                capability=self.capability,
                reversibility="compensating_action",
                resource_layer=self.display_name,
                unwind_mechanism=(
                    "Checks remote ETag/version (or full recorded state when no ETag exists) before "
                    "executing compensating API inverse; holds conflicts in Bucket 2."
                ),
            )
        ]

    def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> dict[str, Any]:
        if tool_name != self._tool_name:
            raise ValueError(f"Unsupported tool '{tool_name}' for connector '{self.connector_id}'")

        resource_id = str(args["resource_id"])
        updates = dict(args.get("updates") or {})
        pre_state = self._fetch_fn(resource_id) or {}

        intent_id = None
        if ctx.intent_store is not None:
            intent_id = ctx.intent_store.log_intent(
                run_id=ctx.run_id,
                kind=self._intent_kind,
                target_name=resource_id,
                action=tool_name,
                details={"pre_state": pre_state, "updates": updates},
            )

        try:
            after_state = self._mutate_fn(resource_id, updates)
        except Exception as exc:
            if intent_id and ctx.intent_store is not None:
                ctx.intent_store.confirm_intent(
                    intent_id=intent_id,
                    run_id=ctx.run_id,
                    status="FAILED",
                    details={"pre_state": pre_state, "error": str(exc)},
                )
            raise

        if intent_id and ctx.intent_store is not None:
            ctx.intent_store.confirm_intent(
                intent_id=intent_id,
                run_id=ctx.run_id,
                status="COMMITTED",
                details={
                    "pre_state": pre_state,
                    "after_state": after_state,
                    "expected_after_etag": after_state.get("etag"),
                },
            )
        return after_state

    def map_blast_radius(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=True)

    def apply_unwind(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=False)

    def _run_recovery(self, ctx: RewindContext, *, dry_run: bool) -> ConnectorRewindOutcome:
        if not ctx.run_id or ctx.intent_store is None:
            return ConnectorRewindOutcome(
                connector_id=self.connector_id,
                display_name=self.display_name,
                capability=self.capability,
            )

        intents = [
            it
            for it in ctx.intent_store.load_intents(ctx.run_id, kind=self._intent_kind)
            if it["status"] in ("PENDING", "COMMITTED", "REWOUND")
        ]
        if not intents:
            return ConnectorRewindOutcome(
                connector_id=self.connector_id,
                display_name=self.display_name,
                capability=self.capability,
            )

        intents_by_res: dict[str, list[dict[str, Any]]] = {}
        for it in intents:
            intents_by_res.setdefault(it["target_name"], []).append(it)

        rewound: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        irreversible: list[dict[str, Any]] = []

        for rid, res_intents in intents_by_res.items():
            if all(it["status"] == "REWOUND" for it in res_intents):
                rewound.append(
                    {
                        "item_id": f"compensating:{self.connector_id}:{rid}",
                        "connector_id": self.connector_id,
                        "resource_id": rid,
                        "status": "already_compensated",
                    }
                )
                continue

            if any(it["status"] == "PENDING" for it in res_intents):
                irreversible.append(
                    {
                        "item_id": f"compensating:{self.connector_id}:{rid}",
                        "connector_id": self.connector_id,
                        "kind": "pending_outcome_unknown",
                        "provider": self.display_name,
                        "resource_id": rid,
                        "status": "outcome_unknown",
                        "note": (
                            f"Write-ahead intent for '{rid}' remained PENDING (process crashed before "
                            "confirmation). Inspect live remote state manually before compensating."
                        ),
                    }
                )
                continue

            committed = [it for it in res_intents if it["status"] == "COMMITTED"]
            if not committed:
                continue
            first_it = committed[0]
            latest_it = committed[-1]
            latest_details = latest_it.get("details") or {}
            pre_state = dict((first_it.get("details") or {}).get("pre_state") or {})
            expected_etag = latest_details.get("expected_after_etag")
            recorded_after_state = latest_details.get("after_state")
            live_state = self._fetch_fn(rid)
            live_etag = live_state.get("etag") if isinstance(live_state, dict) else None

            if expected_etag is not None:
                if live_etag != expected_etag:
                    conflicts.append(
                        {
                            "conflict_id": f"conflict:{self.connector_id}:{rid}",
                            "connector_id": self.connector_id,
                            "table": self.display_name,
                            "keys": {"resource_id": rid},
                            "pre_run_values": pre_state,
                            "reason": (
                                f"Remote ETag drifted after agent write ({expected_etag} -> {live_etag}); "
                                "held compensating action to avoid overwriting human edits."
                            ),
                            "recommended_action": (
                                f"Compare live resource '{rid}' against pre-run snapshot before compensating."
                            ),
                        }
                    )
                    continue
            else:
                if not isinstance(recorded_after_state, dict) or live_state != recorded_after_state:
                    conflicts.append(
                        {
                            "conflict_id": f"conflict:{self.connector_id}:{rid}",
                            "connector_id": self.connector_id,
                            "table": self.display_name,
                            "keys": {"resource_id": rid},
                            "pre_run_values": pre_state,
                            "reason": (
                                "Remote API returned no ETag and live resource state differs from recorded "
                                "post-agent state; held compensating action to prevent silent overwrites."
                            ),
                            "recommended_action": (
                                f"Compare live resource '{rid}' against pre-run snapshot before compensating."
                            ),
                        }
                    )
                    continue

            if dry_run:
                rewound.append(
                    {
                        "item_id": f"compensating:{self.connector_id}:{rid}",
                        "connector_id": self.connector_id,
                        "resource_id": rid,
                        "status": "would_compensate",
                        "restore_target": pre_state,
                    }
                )
                continue

            try:
                comp_res = self._compensate_fn(rid, pre_state, expected_etag)
                for it in committed:
                    ctx.intent_store.confirm_intent(
                        intent_id=it["intent_id"],
                        run_id=ctx.run_id,
                        status="REWOUND",
                    )
                rewound.append(
                    {
                        "item_id": f"compensating:{self.connector_id}:{rid}",
                        "connector_id": self.connector_id,
                        "resource_id": rid,
                        "status": "compensated",
                        "result": comp_res,
                    }
                )
            except Exception as exc:
                irreversible.append(
                    {
                        "item_id": f"compensating:{self.connector_id}:{rid}",
                        "connector_id": self.connector_id,
                        "kind": "compensating_failed",
                        "provider": self.display_name,
                        "resource_id": rid,
                        "status": "compensation_rejected",
                        "note": f"Compensating API call failed ({exc}); reconcile resource '{rid}' manually.",
                    }
                )

        return ConnectorRewindOutcome(
            connector_id=self.connector_id,
            display_name=self.display_name,
            capability=self.capability,
            rewound_items=rewound,
            conflicts=conflicts,
            irreversible_items=irreversible,
        )
