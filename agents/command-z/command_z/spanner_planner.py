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

"""Schema-agnostic, offline-testable Spanner Change Stream conflict-safe planner.

Works for any single-table or parent/child interleaved Spanner schema defined via
`SpannerSchemaConfig` and `TableSpec`. Zero application-domain tables hardcoded.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import datetime
import decimal
import json
import math
import re
from typing import Any

__all__ = [
    "SpannerSchemaConfig",
    "TableSpec",
    "coerce_spanner_value",
    "parse_commit_timestamp",
    "plan_unit_rewinds",
    "verify_unit_matches_agent_after_state",
]


@dataclass(frozen=True)
class TableSpec:
    """Declarative specification for one Spanner table tracked in a conflict unit."""

    name: str
    pk_cols: tuple[str, ...]
    columns: tuple[str, ...]
    unit_key_col: str
    insert_order: int = 0
    delete_order: int = 0
    parent_table: str | None = None
    commit_timestamp_cols: tuple[str, ...] = ()


@dataclass(frozen=True)
class SpannerSchemaConfig:
    """Parent/child Spanner schema topology treated as one atomic conflict unit."""

    tables: tuple[TableSpec, ...]
    unit_label: str = "EntityUnit"
    root_table: str = ""

    def table_map(self) -> dict[str, TableSpec]:
        return {t.name: t for t in self.tables}

    def root_spec(self) -> TableSpec:
        tmap = self.table_map()
        if self.root_table and self.root_table in tmap:
            return tmap[self.root_table]
        for t in self.tables:
            if t.parent_table is None:
                return t
        return self.tables[0]

    def child_specs(self) -> list[TableSpec]:
        root = self.root_spec().name
        return [t for t in self.tables if t.name != root]


def parse_commit_timestamp(raw: Any) -> datetime.datetime:
    """Parse RFC 3339 / ISO 8601 Spanner commit timestamps accurately for ordering."""
    if isinstance(raw, datetime.datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=datetime.timezone.utc)
    text = str(raw or "").strip()
    if not text:
        return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    normalized = text.replace("Z", "+00:00")
    # Python 3.11+ handles fractional digits cleanly; truncate nanoseconds > 6 digits if present.
    if "." in normalized:
        head, tail = normalized.split(".", 1)
        frac = []
        idx = 0
        while idx < len(tail) and tail[idx].isdigit():
            frac.append(tail[idx])
            idx += 1
        rest = tail[idx:]
        micros = "".join(frac)[:6].ljust(6, "0")
        normalized = f"{head}.{micros}{rest}"
    dt = datetime.datetime.fromisoformat(normalized)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.timezone.utc)


def coerce_spanner_value(col_name: str, raw_val: Any, col_types: dict[str, str]) -> Any:
    if raw_val is None:
        return None
    code = col_types.get(col_name, "STRING")
    if code == "INT64":
        return int(raw_val)
    if code == "FLOAT64":
        return float(raw_val)
    if code == "BOOL":
        if isinstance(raw_val, bool):
            return raw_val
        return str(raw_val).lower() == "true"
    if code == "TIMESTAMP":
        return parse_commit_timestamp(raw_val)
    return str(raw_val)


_RFC3339_TIMESTAMP_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?([Zz]|[+-]\d{2}:\d{2})$"
)
_NAIVE_ISO_TIMESTAMP_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?$"
)
_ASCII_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")


def _timestamp_compare_key(
    val: Any, *, allow_naive_str: bool = False
) -> tuple[str, datetime.datetime, int] | None:
    """Return a canonical UTC (tag, second_dt, nanoseconds) key for Spanner TIMESTAMP values."""
    if isinstance(val, datetime.datetime):
        # Extract sub-second nanoseconds before timezone conversion because
        # google.api_core.datetime_helpers.DatetimeWithNanoseconds.astimezone() resets .nanosecond.
        raw_nano = getattr(val, "nanosecond", 0) or 0
        nanos = int(raw_nano) if raw_nano else val.microsecond * 1000
        aware = val if val.tzinfo is not None else val.replace(tzinfo=datetime.timezone.utc)
        try:
            dt_utc = aware.astimezone(datetime.timezone.utc)
        except OverflowError:
            return None
        sec_dt = datetime.datetime(
            dt_utc.year,
            dt_utc.month,
            dt_utc.day,
            dt_utc.hour,
            dt_utc.minute,
            dt_utc.second,
            tzinfo=datetime.timezone.utc,
        )
        return ("_ts", sec_dt, nanos)

    if not isinstance(val, str):
        return None

    candidate = val.strip() if allow_naive_str else val
    match = _RFC3339_TIMESTAMP_RE.match(candidate)
    if match is not None:
        date_part, time_part, frac_part, tz_part = match.groups()
        tz_norm = "+00:00" if tz_part in ("Z", "z") else tz_part
    elif allow_naive_str:
        naive_match = _NAIVE_ISO_TIMESTAMP_RE.match(candidate)
        if naive_match is None:
            return None
        date_part, time_part, frac_part = naive_match.groups()
        tz_norm = "+00:00"
    else:
        return None

    try:
        dt = datetime.datetime.fromisoformat(f"{date_part}T{time_part}{tz_norm}")
        dt_utc = dt.astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError):
        return None
    sec_dt = datetime.datetime(
        dt_utc.year,
        dt_utc.month,
        dt_utc.day,
        dt_utc.hour,
        dt_utc.minute,
        dt_utc.second,
        tzinfo=datetime.timezone.utc,
    )
    nanos = int(frac_part.ljust(9, "0")) if frac_part else 0
    return ("_ts", sec_dt, nanos)


def _norm_compare(val: Any, col_type: str | None = None) -> Any:
    if val is None:
        return None
    if col_type == "STRING":
        return str(val)
    if col_type == "BOOL":
        if isinstance(val, bool):
            return ("_bool", val)
        low = str(val).strip().lower()
        if low == "true":
            return ("_bool", True)
        if low == "false":
            return ("_bool", False)
        return str(val)
    if col_type == "INT64":
        if isinstance(val, bool):
            return ("_bool", val)
        try:
            return int(val)
        except (TypeError, ValueError):
            return str(val)
    if col_type == "FLOAT64":
        if isinstance(val, bool):
            return ("_bool", val)
        try:
            f = float(val)
            return ("_nan",) if math.isnan(f) else f
        except (TypeError, ValueError):
            return str(val)
    if col_type == "NUMERIC":
        if isinstance(val, bool):
            return ("_bool", val)
        try:
            d = decimal.Decimal(str(val))
            return ("_nan",) if d.is_nan() else d
        except decimal.InvalidOperation:
            return str(val)
    if col_type == "BYTES":
        if isinstance(val, (bytes, bytearray)):
            return ("_bytes", base64.b64encode(bytes(val)).decode("ascii"))
        return ("_bytes", str(val))
    if col_type == "JSON":
        if isinstance(val, str):
            try:
                parsed = json.loads(val)
                return ("_json", json.dumps(parsed, sort_keys=True, separators=(",", ":")))
            except ValueError:
                return str(val)
        try:
            return ("_json", json.dumps(val, sort_keys=True, separators=(",", ":")))
        except (TypeError, ValueError):
            return str(val)
    if col_type == "TIMESTAMP":
        ts_key = _timestamp_compare_key(val, allow_naive_str=True)
        return ts_key if ts_key is not None else str(val)

    if isinstance(val, bool):
        return ("_bool", val)
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return ("_nan",) if math.isnan(val) else val
    if isinstance(val, decimal.Decimal):
        return ("_nan",) if val.is_nan() else val
    if isinstance(val, (bytes, bytearray)):
        return ("_bytes", base64.b64encode(bytes(val)).decode("ascii"))
    if isinstance(val, (list, tuple)):
        return ("_seq", tuple(_norm_compare(item) for item in val))
    if isinstance(val, dict):
        try:
            return ("_json", json.dumps(val, sort_keys=True, separators=(",", ":")))
        except (TypeError, ValueError):
            return str(val)
    if isinstance(val, datetime.datetime):
        ts_key = _timestamp_compare_key(val)
        return ts_key if ts_key is not None else str(val)
    if isinstance(val, str):
        ts_key = _timestamp_compare_key(val, allow_naive_str=False)
        if ts_key is not None:
            return ts_key
        if _ASCII_INT_RE.match(val):
            return int(val)
        return val
    return str(val)


def _pk_tuple(table_spec: TableSpec | None, keys_dict: dict[str, Any]) -> tuple[str, ...]:
    pk_cols = table_spec.pk_cols if table_spec is not None else tuple(sorted(keys_dict.keys()))
    return tuple(str(keys_dict.get(c)) for c in pk_cols)


def plan_unit_rewinds(
    all_records: list[dict[str, Any]],
    target_tag: str,
    schema: SpannerSchemaConfig,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Group Spanner Change Stream records by atomic unit key and plan safe inverse ops.

    Returns:
      - unit_ops: dict[unit_id -> list[planned_row_op]] for clean units
      - unit_conflicts: list of conflict dicts (entire unit held when ANY row in the unit conflicted)
      - live_window_human_activity: non-target writes committed after the target run's first write
      - col_types_by_table: column type map extracted from Change Stream metadata
    """
    tmap = schema.table_map()
    root_spec = schema.root_spec()
    unit_key_col = root_spec.unit_key_col

    row_events: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
    col_types_by_table: dict[str, dict[str, str]] = {}
    first_target_ts: datetime.datetime | None = None

    # Sort input records strictly by parsed commit timestamp + record sequence for deterministic merging.
    sorted_records = sorted(
        all_records,
        key=lambda r: (parse_commit_timestamp(r.get("commit_timestamp")), str(r.get("record_sequence") or "")),
    )

    for rec in sorted_records:
        table = rec["table_name"]
        if table not in tmap:
            continue
        spec = tmap[table]
        ct_map = col_types_by_table.setdefault(table, {})
        for ct in rec.get("column_types") or []:
            ct_map[ct["name"]] = ct["code"]

        rec_ts = parse_commit_timestamp(rec["commit_timestamp"])
        if rec["transaction_tag"] == target_tag:
            if first_target_ts is None or rec_ts < first_target_ts:
                first_target_ts = rec_ts

        for mod in rec["mods"]:
            pk = _pk_tuple(spec, mod["keys"])
            row_events.setdefault((table, pk), []).append(
                {
                    "table_name": table,
                    "pk": pk,
                    "keys": mod["keys"],
                    "old_values": mod["old_values"],
                    "new_values": mod["new_values"],
                    "mod_type": rec["mod_type"],
                    "commit_timestamp": rec["commit_timestamp"],
                    "commit_dt": rec_ts,
                    "server_transaction_id": rec["server_transaction_id"],
                    "record_sequence": rec["record_sequence"],
                    "transaction_tag": rec["transaction_tag"],
                }
            )

    live_window_human_activity: list[dict[str, Any]] = []
    if first_target_ts is not None:
        seen_tx: set[tuple[str, str, str]] = set()
        for rec in sorted_records:
            if rec["table_name"] not in tmap:
                continue
            tag = rec["transaction_tag"]
            rec_ts = parse_commit_timestamp(rec["commit_timestamp"])
            if (
                tag
                and tag != target_tag
                and not tag.startswith("seed:")
                and not tag.startswith("rewind:")
                and rec_ts >= first_target_ts
            ):
                for mod in rec["mods"]:
                    sig = (
                        rec["server_transaction_id"],
                        rec["table_name"],
                        json.dumps(mod["keys"], sort_keys=True),
                    )
                    if sig in seen_tx:
                        continue
                    seen_tx.add(sig)
                    live_window_human_activity.append(
                        {
                            "actor": tag,
                            "table": rec["table_name"],
                            "mod_type": rec["mod_type"],
                            "keys": mod["keys"],
                            "new_values": mod.get("new_values") or {},
                            "commit_timestamp": rec["commit_timestamp"],
                        }
                    )

    units: dict[str, list[tuple[tuple[str, tuple[str, ...]], list[dict[str, Any]]]]] = {}
    for (table, pk), events in row_events.items():
        spec = tmap[table]
        uid = str(events[0]["keys"].get(spec.unit_key_col))
        units.setdefault(uid, []).append(((table, pk), events))

    unit_ops: dict[str, list[dict[str, Any]]] = {}
    unit_conflicts: list[dict[str, Any]] = []

    for unit_id, unit_rows in units.items():
        touched_in_unit = [
            ((table, pk), events)
            for (table, pk), events in unit_rows
            if any(e["transaction_tag"] == target_tag for e in events)
        ]
        if not touched_in_unit:
            continue

        unit_first_target_ts = min(
            e["commit_dt"]
            for (_, _), events in touched_in_unit
            for e in events
            if e["transaction_tag"] == target_tag
        )

        pre_run_root: dict[str, Any] = {}
        agent_actions_summary: list[str] = []
        for (table, _), events in touched_in_unit:
            t_evs = [e for e in events if e["transaction_tag"] == target_tag]
            agent_actions_summary.append(f"{table} {t_evs[-1]['mod_type']}")
            if table == root_spec.name:
                for ev in reversed(t_evs):
                    for col, val in ev["old_values"].items():
                        pre_run_root[col] = val

        later_unit_events: list[dict[str, Any]] = []
        for (table, pk), events in unit_rows:
            target_indices = [i for i, e in enumerate(events) if e["transaction_tag"] == target_tag]
            if target_indices:
                for e in events[target_indices[0] + 1 :]:
                    if e["transaction_tag"] != target_tag:
                        later_unit_events.append(e)
            else:
                for e in events:
                    if e["transaction_tag"] != target_tag and e["commit_dt"] >= unit_first_target_ts:
                        later_unit_events.append(e)

        if later_unit_events:
            latest_other = max(later_unit_events, key=lambda e: (e["commit_dt"], str(e["record_sequence"])))
            unit_conflicts.append(
                {
                    "conflict_id": f"conflict:{schema.unit_label}:{unit_id}",
                    "table": schema.unit_label,
                    "unit_id": unit_id,
                    "keys": {unit_key_col: unit_id},
                    "pre_run_values": pre_run_root,
                    "agent_actions": sorted(set(agent_actions_summary)),
                    "reason": (
                        f"{schema.unit_label} '{unit_id}' had concurrent activity afterward by "
                        f"{latest_other['transaction_tag'] or 'another actor'} "
                        f"({latest_other['table_name']} {latest_other['mod_type']} at {latest_other['commit_timestamp']}). "
                        f"Held entire {schema.unit_label} for human review to avoid split state."
                    ),
                    "later_actor": latest_other["transaction_tag"],
                    "later_table": latest_other["table_name"],
                    "later_mod_type": latest_other["mod_type"],
                    "later_timestamp": latest_other["commit_timestamp"],
                    "later_values": latest_other["new_values"] or {"_mod": latest_other["mod_type"]},
                    "recommended_action": (
                        f"Inspect live {schema.unit_label} '{unit_id}' against pre-run state and reconcile manually."
                    ),
                }
            )
            continue

        planned_for_unit: list[dict[str, Any]] = []
        for (table, pk), events in touched_in_unit:
            target_evs = [e for e in events if e["transaction_tag"] == target_tag]
            first_ev = target_evs[0]
            last_ev = target_evs[-1]

            earliest_old: dict[str, Any] = {}
            for ev in reversed(target_evs):
                for col, val in ev["old_values"].items():
                    earliest_old[col] = val

            expected_after_cols: dict[str, Any] = {}
            for ev in target_evs:
                for col, val in ev["new_values"].items():
                    expected_after_cols[col] = val

            if first_ev["mod_type"] == "INSERT":
                if last_ev["mod_type"] == "DELETE":
                    continue
                planned_for_unit.append(
                    {
                        "op": "DELETE",
                        "table": table,
                        "keys": first_ev["keys"],
                        "old_values": {},
                        "expected_exists": True,
                        "expected_cols": expected_after_cols,
                        "agent_mod": "INSERT",
                    }
                )
            elif last_ev["mod_type"] == "DELETE":
                planned_for_unit.append(
                    {
                        "op": "INSERT",
                        "table": table,
                        "keys": first_ev["keys"],
                        "old_values": earliest_old,
                        "expected_exists": False,
                        "expected_cols": {},
                        "agent_mod": "UPDATE+DELETE" if first_ev["mod_type"] == "UPDATE" else "DELETE",
                    }
                )
            else:
                planned_for_unit.append(
                    {
                        "op": "UPDATE",
                        "table": table,
                        "keys": first_ev["keys"],
                        "old_values": earliest_old,
                        "expected_exists": True,
                        "expected_cols": expected_after_cols,
                        "agent_mod": "UPDATE",
                    }
                )

        if planned_for_unit:
            unit_ops[unit_id] = planned_for_unit

    return unit_ops, unit_conflicts, live_window_human_activity, col_types_by_table


def verify_unit_matches_agent_after_state(
    unit_id: str,
    ops: list[dict[str, Any]],
    live_rows_by_table: dict[str, dict[tuple[str, ...], dict[str, Any]]],
    schema: SpannerSchemaConfig,
    col_types_by_table: dict[str, dict[str, str]] | None = None,
) -> str | None:
    """Inside the rewind transaction, verify no concurrent writer mutated any row in this unit."""
    tmap = schema.table_map()
    root_name = schema.root_spec().name

    planned_deletes_by_table: dict[str, set[tuple[str, ...]]] = {}
    for op in ops:
        if op["op"] == "DELETE":
            spec = tmap[op["table"]]
            planned_deletes_by_table.setdefault(op["table"], set()).add(_pk_tuple(spec, op["keys"]))

    for op in ops:
        table = op["table"]
        spec = tmap[table]
        pk = _pk_tuple(spec, op["keys"])
        live_row = (live_rows_by_table.get(table) or {}).get(pk)
        skip_cols = set(spec.commit_timestamp_cols)
        ct_map = (col_types_by_table or {}).get(table, {})

        if op["expected_exists"]:
            if live_row is None:
                return f"{table} row '{pk}' in unit '{unit_id}' was deleted concurrently before rewind committed."
            for col, exp_val in op["expected_cols"].items():
                if col in skip_cols:
                    continue
                col_type = ct_map.get(col)
                if _norm_compare(live_row.get(col), col_type) != _norm_compare(exp_val, col_type):
                    return (
                        f"{table} row '{pk}' column '{col}' changed concurrently "
                        f"(expected {exp_val!r}, live {live_row.get(col)!r})."
                    )
            if table == root_name and op["op"] == "DELETE":
                for child_spec in schema.child_specs():
                    live_child_pks = set((live_rows_by_table.get(child_spec.name) or {}).keys())
                    planned_child_dels = planned_deletes_by_table.get(child_spec.name, set())
                    unexpected = live_child_pks - planned_child_dels
                    if unexpected:
                        return (
                            f"{root_name} '{unit_id}' has child rows in {child_spec.name} "
                            f"{sorted(unexpected)} added by another actor; skipped delete to prevent cascade loss."
                        )
        else:
            if live_row is not None:
                return f"{table} row '{pk}' in unit '{unit_id}' was re-created concurrently before rewind committed."

    return None
