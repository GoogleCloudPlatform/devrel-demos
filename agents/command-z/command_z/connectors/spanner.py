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

"""Schema-agnostic Spanner RecoveryConnector (CONFLICT_SAFE_UNWIND).

Configure with any `SpannerSchemaConfig` (single table or parent/child interleaved
tables) and your application's tool handlers. Zero application-domain tables are
hardcoded in this module.
"""

from __future__ import annotations

import datetime
import re
from typing import Any, Callable

from google.cloud import spanner

from command_z.change_stream import read_change_stream_records
from command_z.connector import (
    ConnectorRewindOutcome,
    QuarantinedRunError,
    RewindCapability,
    RewindContext,
    ToolCallContext,
    ToolSpec,
)
from command_z.spanner_planner import (
    SpannerSchemaConfig,
    TableSpec,
    coerce_spanner_value,
    plan_unit_rewinds,
    verify_unit_matches_agent_after_state,
)
from command_z.spanner_store import (
    assert_not_quarantined_in_tx,
    get_database,
    run_tagged_tx,
    utc_now,
)

__all__ = [
    "SpannerConnector",
    "SpannerToolExecutor",
    "run_quarantine_guarded_tx",
]

SpannerToolExecutor = Callable[[str, dict[str, Any], ToolCallContext], dict[str, Any]]
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_identifier(ident: str, label: str) -> str:
    if not _IDENT_RE.match(ident):
        raise ValueError(f"Invalid Spanner {label} identifier: {ident!r}")
    return ident


def _validate_schema(schema: SpannerSchemaConfig) -> None:
    if not schema.tables:
        raise ValueError("SpannerSchemaConfig must define at least one TableSpec.")
    for spec in schema.tables:
        _validate_identifier(spec.name, "table")
        _validate_identifier(spec.unit_key_col, "unit_key_col")
        if not spec.pk_cols:
            raise ValueError(f"TableSpec '{spec.name}' must define at least one primary key column.")
        for col in spec.pk_cols:
            _validate_identifier(col, "pk_col")
        for col in spec.columns:
            _validate_identifier(col, "column")


def _pk_tuple(spec: TableSpec, row_dict: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(row_dict.get(c)) for c in spec.pk_cols)


def run_quarantine_guarded_tx(
    *,
    run_id: str,
    tx_tag: str,
    tool_name: str,
    fn: Callable[[Any], Any],
) -> Any:
    """Run a tagged Spanner transaction that aborts atomically if run_id is quarantined."""
    sentinel = object()

    def _wrapped(tx):
        if not assert_not_quarantined_in_tx(tx, run_id):
            return sentinel
        return fn(tx)

    result = run_tagged_tx(tx_tag, _wrapped)
    if result is sentinel:
        raise QuarantinedRunError(run_id=run_id, tool_name=tool_name)
    return result


class SpannerConnector:
    """Schema-agnostic Spanner Change Streams connector with verified atomic unit rewind."""

    capability = RewindCapability.CONFLICT_SAFE_UNWIND

    def __init__(
        self,
        *,
        schema: SpannerSchemaConfig,
        tools: list[ToolSpec] | None = None,
        tool_executor: SpannerToolExecutor | None = None,
        connector_id: str = "spanner",
        display_name: str | None = None,
        description: str | None = None,
        change_stream_reader: Callable[..., list[dict[str, Any]]] | None = None,
        post_recovery_metadata_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        _validate_schema(schema)
        self.schema = schema
        self.connector_id = connector_id
        table_names = " + ".join(t.name for t in schema.tables)
        self.display_name = display_name or f"Spanner ({table_names})"
        self.description = description or (
            "Reads native OLD_AND_NEW_VALUES Spanner Change Streams filtered by transaction_tag "
            f"and applies atomic per-{schema.unit_label} verified inverse transactions."
        )
        self._tools = list(tools or [])
        self._tool_executor = tool_executor
        self._change_stream_reader = change_stream_reader or read_change_stream_records
        self._post_recovery_metadata_fn = post_recovery_metadata_fn

    def tool_specs(self) -> list[ToolSpec]:
        return list(self._tools)

    def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> dict[str, Any]:
        if self._tool_executor is None:
            raise ValueError(
                f"SpannerConnector '{self.connector_id}' has no tool_executor configured for '{tool_name}'."
            )
        return self._tool_executor(tool_name, args, ctx)

    def map_blast_radius(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=True)

    def apply_unwind(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=False)

    def _run_recovery(self, ctx: RewindContext, *, dry_run: bool) -> ConnectorRewindOutcome:
        query_start = ctx.window_start - datetime.timedelta(seconds=2)
        query_end = utc_now()
        all_records = self._change_stream_reader(start_time=query_start, end_time=query_end)

        unit_ops, conflicts, live_human_activity, col_types_by_table = plan_unit_rewinds(
            all_records=all_records,
            target_tag=ctx.target_tag,
            schema=self.schema,
        )

        tmap = self.schema.table_map()
        root_spec = self.schema.root_spec()
        db_rewound: list[dict[str, Any]] = []
        tx_conflicts: list[dict[str, Any]] = []

        if unit_ops and not dry_run:
            applied_collector: list[dict[str, Any]] = []
            conflict_collector: list[dict[str, Any]] = []

            def _verified_forward_rewind(tx):
                applied_collector.clear()
                conflict_collector.clear()

                for unit_id, ops in unit_ops.items():
                    live_rows_by_table: dict[str, dict[tuple[str, ...], dict[str, Any]]] = {}
                    for spec in self.schema.tables:
                        ct_map = col_types_by_table.get(spec.name, {})
                        uid_type_code = ct_map.get(spec.unit_key_col, "STRING")
                        uid_val = coerce_spanner_value(spec.unit_key_col, unit_id, ct_map)
                        uid_param_type = (
                            spanner.param_types.INT64
                            if uid_type_code == "INT64"
                            else spanner.param_types.STRING
                        )
                        cols_sql = ", ".join(spec.columns)
                        rows = list(
                            tx.execute_sql(
                                f"SELECT {cols_sql} FROM {spec.name} WHERE {spec.unit_key_col} = @uid",
                                params={"uid": uid_val},
                                param_types={"uid": uid_param_type},
                            )
                        )
                        table_live: dict[tuple[str, ...], dict[str, Any]] = {}
                        for r in rows:
                            rdict = dict(zip(spec.columns, r))
                            table_live[_pk_tuple(spec, rdict)] = rdict
                        live_rows_by_table[spec.name] = table_live

                    unit_conflict_reason = verify_unit_matches_agent_after_state(
                        unit_id=unit_id,
                        ops=ops,
                        live_rows_by_table=live_rows_by_table,
                        schema=self.schema,
                        col_types_by_table=col_types_by_table,
                    )
                    if unit_conflict_reason:
                        pre_root = next(
                            (o.get("old_values", {}) for o in ops if o.get("table") == root_spec.name),
                            {},
                        )
                        conflict_collector.append(
                            {
                                "conflict_id": f"conflict:{self.schema.unit_label}:{unit_id}",
                                "connector_id": self.connector_id,
                                "table": self.schema.unit_label,
                                "unit_id": unit_id,
                                "keys": {root_spec.unit_key_col: unit_id},
                                "pre_run_values": pre_root,
                                "reason": unit_conflict_reason,
                                "later_actor": "concurrent_live_write",
                                "recommended_action": (
                                    f"Inspect live {self.schema.unit_label} '{unit_id}' against pre-run "
                                    "snapshot before reconciling manually."
                                ),
                            }
                        )
                        continue

                    inserts = sorted(
                        [o for o in ops if o["op"] == "INSERT"],
                        key=lambda o: tmap[o["table"]].insert_order,
                    )
                    updates = [o for o in ops if o["op"] == "UPDATE"]
                    deletes = sorted(
                        [o for o in ops if o["op"] == "DELETE"],
                        key=lambda o: tmap[o["table"]].delete_order,
                    )
                    for op in inserts + updates + deletes:
                        table = op["table"]
                        spec = tmap[table]
                        ct_map = col_types_by_table.get(table, {})
                        pk_cols = spec.pk_cols

                        if op["op"] == "INSERT":
                            row_dict: dict[str, Any] = {}
                            for k in pk_cols:
                                row_dict[k] = coerce_spanner_value(k, op["keys"][k], ct_map)
                            for col, val in op["old_values"].items():
                                row_dict[col] = coerce_spanner_value(col, val, ct_map)
                            for ts_col in spec.commit_timestamp_cols:
                                if ts_col not in row_dict:
                                    row_dict[ts_col] = spanner.COMMIT_TIMESTAMP
                            cols = [c for c in spec.columns if c in row_dict]
                            vals = [row_dict[c] for c in cols]
                            tx.insert(table=table, columns=cols, values=[vals])
                        elif op["op"] == "UPDATE":
                            cols = list(pk_cols)
                            vals = [coerce_spanner_value(k, op["keys"][k], ct_map) for k in pk_cols]
                            for col, val in op["old_values"].items():
                                if col not in pk_cols:
                                    cols.append(col)
                                    vals.append(coerce_spanner_value(col, val, ct_map))
                            tx.update(table=table, columns=cols, values=[vals])
                        elif op["op"] == "DELETE":
                            key_vals = [coerce_spanner_value(k, op["keys"][k], ct_map) for k in pk_cols]
                            tx.delete(table=table, keyset=spanner.KeySet(keys=[key_vals]))

                        applied_collector.append(
                            {
                                "connector_id": self.connector_id,
                                "table": table,
                                "keys": op["keys"],
                                "agent_did": op["agent_mod"],
                                "rewind_applied": op["op"],
                                "restored_values": op["old_values"],
                            }
                        )

            run_tagged_tx(ctx.rewind_tag, _verified_forward_rewind)
            db_rewound = applied_collector
            tx_conflicts = conflict_collector
        elif dry_run:
            for ops in unit_ops.values():
                for op in ops:
                    db_rewound.append(
                        {
                            "connector_id": self.connector_id,
                            "table": op["table"],
                            "keys": op["keys"],
                            "agent_did": op["agent_mod"],
                            "rewind_applied": f"WOULD_{op['op']}",
                            "restored_values": op["old_values"],
                            "op": op["op"],
                        }
                    )

        all_conflicts = [
            {**c, "connector_id": self.connector_id} for c in (conflicts + tx_conflicts)
        ]

        extra_meta: dict[str, Any] = {
            "change_stream_records_scanned": len(all_records),
            "spanner_rows": db_rewound,
        }
        if self._post_recovery_metadata_fn is not None:
            extra_meta.update(self._post_recovery_metadata_fn() or {})

        return ConnectorRewindOutcome(
            connector_id=self.connector_id,
            display_name=self.display_name,
            capability=self.capability,
            rewound_items=db_rewound,
            conflicts=all_conflicts,
            live_activity=live_human_activity,
            metadata=extra_meta,
        )
