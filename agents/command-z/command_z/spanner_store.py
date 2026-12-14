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

"""Generic Spanner control-plane store for run quarantine state and ActionIntents.

Contains zero application-domain tables or seed data. Applications define their own
domain schemas and pass a `SpannerSchemaConfig` to `SpannerConnector`.
"""

from __future__ import annotations

import datetime
import json
from typing import Any
import uuid

from google.cloud import spanner

from command_z import config

__all__ = [
    "QUARANTINED_STATUSES",
    "SpannerIntentStore",
    "assert_not_quarantined_in_tx",
    "confirm_action_intent",
    "get_database",
    "is_run_quarantined",
    "load_run_intents",
    "load_run_meta",
    "log_action_intent",
    "make_id",
    "mark_run_quarantined",
    "run_tagged_tx",
    "save_rewind_report",
    "utc_now",
]

QUARANTINED_STATUSES = frozenset({"quarantined", "revoked", "rewound"})

_spanner_client: spanner.Client | None = None
_spanner_database = None


def get_database():
    global _spanner_client, _spanner_database
    if _spanner_database is None:
        if not config.PROJECT_ID:
            raise RuntimeError("COMMAND_Z_PROJECT_ID is not set (configure .env or env var).")
        _spanner_client = spanner.Client(project=config.PROJECT_ID)
        instance = _spanner_client.instance(config.SPANNER_INSTANCE)
        _spanner_database = instance.database(config.SPANNER_DATABASE)
    return _spanner_database


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def make_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def run_tagged_tx(tag: str, fn):
    """Run a Spanner read-write transaction stamped with a native transaction_tag (max 50 chars)."""
    clean_tag = tag[:50]
    db = get_database()

    def _wrapped(tx):
        tx.transaction_tag = clean_tag
        return fn(tx)

    return db.run_in_transaction(_wrapped)


def assert_not_quarantined_in_tx(tx, run_id: str) -> bool:
    """Return True if run_id is allowed to mutate inside an active Spanner transaction."""
    rows = list(
        tx.execute_sql(
            "SELECT Status FROM AgentRuns WHERE RunId = @rid",
            params={"rid": run_id},
            param_types={"rid": spanner.param_types.STRING},
        )
    )
    if rows and str(rows[0][0]) in QUARANTINED_STATUSES:
        return False
    return True


def mark_run_quarantined(
    run_id: str,
    reason: str = "Gateway anomaly quarantine triggered",
    status: str = "quarantined",
) -> dict[str, Any]:
    """Atomically mark a run quarantined/revoked so Turn N+1 and deferred outboxes abort."""
    now = utc_now()
    rule_id = f"gateway-quarantine-{run_id}"
    target_status = status if status in {"quarantined", "revoked"} else "quarantined"

    def _tx(tx):
        updated = tx.execute_update(
            "UPDATE AgentRuns SET Status = @st, EndedAt = COALESCE(EndedAt, @now) "
            "WHERE RunId = @run_id AND Status != 'rewound'",
            params={"run_id": run_id, "st": target_status, "now": now},
            param_types={
                "run_id": spanner.param_types.STRING,
                "st": spanner.param_types.STRING,
                "now": spanner.param_types.TIMESTAMP,
            },
        )
        if updated == 0:
            rows = list(
                tx.execute_sql(
                    "SELECT Status FROM AgentRuns WHERE RunId = @run_id",
                    params={"run_id": run_id},
                    param_types={"run_id": spanner.param_types.STRING},
                )
            )
            if not rows:
                tx.insert(
                    table="AgentRuns",
                    columns=(
                        "RunId",
                        "Scenario",
                        "TaskPrompt",
                        "Status",
                        "UntrustedInput",
                        "StartedAt",
                        "EndedAt",
                    ),
                    values=[
                        (
                            run_id,
                            "unregistered",
                            reason,
                            target_status,
                            False,
                            now,
                            now,
                        )
                    ],
                )

    run_tagged_tx(f"quar:{run_id}", _tx)
    return {
        "run_id": run_id,
        "status": target_status,
        "quarantine_rule_id": rule_id,
        "reason": reason,
        "quarantined_at": now.isoformat(),
    }


def is_run_quarantined(run_id: str) -> bool:
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT Status FROM AgentRuns WHERE RunId = @run_id",
                params={"run_id": run_id},
                param_types={"run_id": spanner.param_types.STRING},
            )
        )
    if not rows:
        return False
    return str(rows[0][0]) in QUARANTINED_STATUSES


def log_action_intent(
    run_id: str,
    kind: str,
    target_name: str,
    action: str,
    pre_generation: int | None = None,
    details: dict[str, Any] | None = None,
) -> str:
    """Persist a PENDING write-ahead intent to Spanner BEFORE executing a side effect."""
    intent_id = make_id("int")
    now = utc_now()

    def _tx(tx):
        tx.insert(
            table="ActionIntents",
            columns=(
                "IntentId",
                "RunId",
                "Kind",
                "TargetName",
                "Action",
                "PreGeneration",
                "NewGeneration",
                "Status",
                "DetailsJson",
                "CreatedAt",
                "UpdatedAt",
            ),
            values=[
                (
                    intent_id,
                    run_id,
                    kind,
                    target_name,
                    action,
                    pre_generation,
                    None,
                    "PENDING",
                    json.dumps(details or {}),
                    now,
                    now,
                )
            ],
        )

    run_tagged_tx(f"intent:{run_id}", _tx)
    return intent_id


def confirm_action_intent(
    intent_id: str,
    run_id: str,
    status: str,
    target_name: str | None = None,
    new_generation: int | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Mark a previously logged intent COMMITTED, FAILED, or REWOUND with resulting metadata."""
    now = utc_now()

    def _tx(tx):
        fields = ["Status = @st", "UpdatedAt = @now"]
        params: dict[str, Any] = {"iid": intent_id, "st": status, "now": now}
        ptypes: dict[str, Any] = {
            "iid": spanner.param_types.STRING,
            "st": spanner.param_types.STRING,
            "now": spanner.param_types.TIMESTAMP,
        }
        if target_name is not None:
            fields.append("TargetName = @tname")
            params["tname"] = target_name
            ptypes["tname"] = spanner.param_types.STRING
        if new_generation is not None:
            fields.append("NewGeneration = @ngen")
            params["ngen"] = int(new_generation)
            ptypes["ngen"] = spanner.param_types.INT64
        if details is not None:
            fields.append("DetailsJson = @det")
            params["det"] = json.dumps(details)
            ptypes["det"] = spanner.param_types.STRING
        tx.execute_update(
            f"UPDATE ActionIntents SET {', '.join(fields)} WHERE IntentId = @iid",
            params=params,
            param_types=ptypes,
        )

    run_tagged_tx(f"intent:{run_id}", _tx)


def load_run_intents(run_id: str, kind: str | None = None) -> list[dict[str, Any]]:
    db = get_database()
    sql = (
        "SELECT IntentId, RunId, Kind, TargetName, Action, PreGeneration, NewGeneration, "
        "Status, DetailsJson, CreatedAt FROM ActionIntents WHERE RunId = @rid"
    )
    params: dict[str, Any] = {"rid": run_id}
    ptypes: dict[str, Any] = {"rid": spanner.param_types.STRING}
    if kind:
        sql += " AND Kind = @kind"
        params["kind"] = kind
        ptypes["kind"] = spanner.param_types.STRING
    sql += " ORDER BY CreatedAt ASC"
    with db.snapshot() as snap:
        rows = list(snap.execute_sql(sql, params=params, param_types=ptypes))
    return [
        {
            "intent_id": r[0],
            "run_id": r[1],
            "kind": r[2],
            "target_name": r[3],
            "action": r[4],
            "pre_generation": int(r[5]) if r[5] is not None else None,
            "new_generation": int(r[6]) if r[6] is not None else None,
            "status": r[7],
            "details": json.loads(r[8]) if r[8] else {},
            "created_at": r[9].isoformat() if r[9] else None,
        }
        for r in rows
    ]


def load_run_meta(run_id: str) -> dict[str, Any] | None:
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT RunId, Scenario, TaskPrompt, Status, UntrustedInput, StartedAt, EndedAt, "
                "TouchedGcsJson, QueuedTasksJson, AgentTraceJson, ScannerVerdictJson, RewindReportJson "
                "FROM AgentRuns WHERE RunId = @run_id",
                params={"run_id": run_id},
                param_types={"run_id": spanner.param_types.STRING},
            )
        )
    if not rows:
        return None
    r = rows[0]
    raw_trace = json.loads(r[9]) if r[9] else []
    trace_meta: dict[str, Any] = {}
    if isinstance(raw_trace, dict):
        trace_meta = {k: v for k, v in raw_trace.items() if k != "calls"}
        trace_calls = raw_trace.get("calls") or []
    else:
        trace_calls = raw_trace
    return {
        "run_id": r[0],
        "scenario": r[1],
        "task_prompt": r[2],
        "status": r[3],
        "untrusted_input": bool(r[4]),
        "started_at": r[5],
        "ended_at": r[6],
        "touched_gcs": json.loads(r[7]) if r[7] else [],
        "queued_tasks": json.loads(r[8]) if r[8] else [],
        "agent_trace": trace_calls,
        "trace_meta": trace_meta,
        "scanner_verdict": json.loads(r[10]) if r[10] else None,
        "rewind_report": json.loads(r[11]) if r[11] else None,
    }


def save_rewind_report(run_id: str, report: dict[str, Any], mark_rewound: bool) -> None:
    now = utc_now()

    def _tx(tx):
        if mark_rewound:
            tx.execute_update(
                "UPDATE AgentRuns SET Status = 'rewound', EndedAt = COALESCE(EndedAt, @now), "
                "RewindReportJson = @rep WHERE RunId = @rid AND Status != 'rewound'",
                params={"rid": run_id, "now": now, "rep": json.dumps(report)},
                param_types={
                    "rid": spanner.param_types.STRING,
                    "now": spanner.param_types.TIMESTAMP,
                    "rep": spanner.param_types.STRING,
                },
            )
        else:
            tx.execute_update(
                "UPDATE AgentRuns SET RewindReportJson = @rep WHERE RunId = @rid AND Status != 'rewound'",
                params={"rid": run_id, "rep": json.dumps(report)},
                param_types={
                    "rid": spanner.param_types.STRING,
                    "rep": spanner.param_types.STRING,
                },
            )

    run_tagged_tx(f"meta:{run_id}", _tx)


class SpannerIntentStore:
    """Spanner-backed IntentStore persisting write-ahead ActionIntents."""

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
        return log_action_intent(
            run_id=run_id,
            kind=kind,
            target_name=target_name,
            action=action,
            pre_generation=pre_generation,
            details=details,
        )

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
        confirm_action_intent(
            intent_id=intent_id,
            run_id=run_id,
            status=status,
            target_name=target_name,
            new_generation=new_generation,
            details=details,
        )

    def load_intents(
        self,
        run_id: str,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        return load_run_intents(run_id, kind=kind)
