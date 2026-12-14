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

"""Pluggable RecoveryConnector protocol, capability tiers, and ConnectorRegistry.

This module intentionally has zero cloud SDK imports so third-party REST/MCP
connectors, unit tests, and sandboxed agent containers can import the contract
directly without pulling in database or storage client libraries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime
from enum import Enum
import threading
from typing import Any, Protocol, runtime_checkable
import uuid

__all__ = [
    "ConnectorRegistry",
    "ConnectorRewindOutcome",
    "InMemoryIntentStore",
    "IntentStore",
    "QuarantinedRunError",
    "RecoveryConnector",
    "RewindCapability",
    "RewindContext",
    "ToolCallContext",
    "ToolSpec",
]


class RewindCapability(str, Enum):
    """Declared recovery guarantee for a connector or tool."""

    CONFLICT_SAFE_UNWIND = "conflict_safe_unwind"
    COMPENSATING_ACTION = "compensating_action"
    DEFERRED_CANCEL = "deferred_cancel"
    AUDIT_ONLY = "audit_only"


class QuarantinedRunError(Exception):
    """Raised when a quarantined or revoked run attempts Turn N+1 tool execution."""

    def __init__(self, run_id: str, tool_name: str) -> None:
        self.run_id = run_id
        self.tool_name = tool_name
        self.quarantine_rule_id = f"gateway-quarantine-{run_id}"
        super().__init__(
            f"Run '{run_id}' is quarantined ({self.quarantine_rule_id}); tool '{tool_name}' blocked."
        )


@runtime_checkable
class IntentStore(Protocol):
    """Write-ahead action intent store decoupling connectors from any specific database."""

    def log_intent(
        self,
        *,
        run_id: str,
        kind: str,
        target_name: str,
        action: str,
        pre_generation: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> str: ...

    def confirm_intent(
        self,
        *,
        intent_id: str,
        run_id: str,
        status: str,
        target_name: str | None = None,
        new_generation: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None: ...

    def load_intents(
        self,
        run_id: str,
        kind: str | None = None,
    ) -> list[dict[str, Any]]: ...


class InMemoryIntentStore:
    """Thread-safe in-memory IntentStore for offline tests and standalone custom connectors."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._intents: list[dict[str, Any]] = []

    def log_intent(
        self,
        *,
        run_id: str,
        kind: str,
        target_name: str,
        action: str,
        pre_generation: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        intent_id = f"int_{uuid.uuid4().hex[:8]}"
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._lock:
            self._intents.append(
                {
                    "intent_id": intent_id,
                    "run_id": run_id,
                    "kind": kind,
                    "target_name": target_name,
                    "action": action,
                    "pre_generation": pre_generation,
                    "new_generation": None,
                    "status": "PENDING",
                    "details": dict(details or {}),
                    "created_at": now,
                }
            )
        return intent_id

    def confirm_intent(
        self,
        *,
        intent_id: str,
        run_id: str,
        status: str,
        target_name: str | None = None,
        new_generation: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            for item in self._intents:
                if item["intent_id"] == intent_id and item["run_id"] == run_id:
                    item["status"] = status
                    if target_name is not None:
                        item["target_name"] = target_name
                    if new_generation is not None:
                        item["new_generation"] = int(new_generation)
                    if details is not None:
                        item["details"] = dict(details)
                    return

    def load_intents(
        self,
        run_id: str,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for item in self._intents:
                if item["run_id"] != run_id:
                    continue
                if kind is not None and item["kind"] != kind:
                    continue
                copied = dict(item)
                copied["details"] = dict(item["details"])
                out.append(copied)
            return out


@dataclass(frozen=True)
class ToolSpec:
    """Declarative tool schema and recovery metadata owned by a RecoveryConnector."""

    name: str
    description: str
    parameters: dict[str, Any]
    capability: RewindCapability
    reversibility: str
    resource_layer: str
    unwind_mechanism: str
    quarantine_enforced: bool = True

    def function_declaration(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }

    def reversibility_metadata(self) -> dict[str, Any]:
        return {
            "capability": self.capability.value,
            "reversibility": self.reversibility,
            "resource_layer": self.resource_layer,
            "unwind_mechanism": self.unwind_mechanism,
            "quarantine_enforced": self.quarantine_enforced,
        }


@dataclass(frozen=True)
class ToolCallContext:
    """Per-call execution context passed by the Tool Gateway to a connector."""

    run_id: str
    tx_tag: str
    untrusted_input: bool = False
    caller_principal: str = "local-agent"
    intent_store: IntentStore | None = None


@dataclass(frozen=True)
class RewindContext:
    """Per-call blast-radius or unwind context passed by the Remediator to each connector."""

    run_id: str | None
    target_tag: str
    rewind_tag: str
    window_start: datetime.datetime
    dry_run: bool = False
    run_meta: dict[str, Any] | None = None
    intent_store: IntentStore | None = None


@dataclass
class ConnectorRewindOutcome:
    """Normalized 3-bucket recovery result returned by every RecoveryConnector."""

    connector_id: str
    display_name: str
    capability: RewindCapability
    rewound_items: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    irreversible_items: list[dict[str, Any]] = field(default_factory=list)
    live_activity: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def summary_dict(self) -> dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "display_name": self.display_name,
            "capability": self.capability.value,
            "rewound_count": len(self.rewound_items),
            "conflicts_count": len(self.conflicts),
            "irreversible_count": len(self.irreversible_items),
            "live_activity_count": len(self.live_activity),
        }


@runtime_checkable
class RecoveryConnector(Protocol):
    """Pluggable connector contract for any GCP, MCP, database, or SaaS backend."""

    connector_id: str
    display_name: str
    capability: RewindCapability
    description: str

    def tool_specs(self) -> list[ToolSpec]: ...

    def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> dict[str, Any]: ...

    def map_blast_radius(self, ctx: RewindContext) -> ConnectorRewindOutcome: ...

    def apply_unwind(self, ctx: RewindContext) -> ConnectorRewindOutcome: ...


class ConnectorRegistry:
    """Ordered registry of RecoveryConnectors for tool dispatch and multi-system rewind."""

    def __init__(self, connectors: list[RecoveryConnector] | None = None) -> None:
        self._connectors: list[RecoveryConnector] = []
        self._by_id: dict[str, RecoveryConnector] = {}
        self._by_tool: dict[str, tuple[RecoveryConnector, ToolSpec]] = {}
        for conn in connectors or []:
            self.register(conn)

    def register(self, connector: RecoveryConnector) -> None:
        cid = connector.connector_id.strip()
        if not cid:
            raise ValueError("Connector must define a non-empty connector_id.")
        if cid in self._by_id:
            raise ValueError(f"Duplicate connector_id registered: '{cid}'")

        specs = connector.tool_specs()
        for spec in specs:
            if spec.name in self._by_tool:
                existing_conn, _ = self._by_tool[spec.name]
                raise ValueError(
                    f"Duplicate tool name '{spec.name}' between '{existing_conn.connector_id}' and '{cid}'"
                )

        self._connectors.append(connector)
        self._by_id[cid] = connector
        for spec in specs:
            self._by_tool[spec.name] = (connector, spec)

    def connectors(self) -> list[RecoveryConnector]:
        return list(self._connectors)

    def get_connector(self, connector_id: str) -> RecoveryConnector | None:
        return self._by_id.get(connector_id)

    def resolve_tool(self, tool_name: str) -> tuple[RecoveryConnector, ToolSpec] | None:
        return self._by_tool.get(tool_name)

    def tool_declarations(self) -> list[dict[str, Any]]:
        decls = [spec.function_declaration() for _, spec in self._by_tool.values()]
        return [{"functionDeclarations": decls}]

    def tool_reversibility_map(self) -> dict[str, dict[str, Any]]:
        return {name: spec.reversibility_metadata() for name, (_, spec) in self._by_tool.items()}

    def describe_connectors(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for conn in self._connectors:
            specs = conn.tool_specs()
            out.append(
                {
                    "connector_id": conn.connector_id,
                    "display_name": conn.display_name,
                    "capability": conn.capability.value,
                    "description": getattr(conn, "description", ""),
                    "tools": [
                        {
                            "name": s.name,
                            "capability": s.capability.value,
                            "reversibility": s.reversibility,
                            "resource_layer": s.resource_layer,
                            "unwind_mechanism": s.unwind_mechanism,
                        }
                        for s in specs
                    ],
                }
            )
        return out
