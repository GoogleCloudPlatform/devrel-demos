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

"""Cloud Tasks OIDC deferred outbox helpers and RecoveryConnector (DEFERRED_CANCEL)."""

from __future__ import annotations

import datetime
import json
from typing import Any, Callable

from google.api_core import exceptions as gcp_exceptions
from google.cloud import spanner, tasks_v2
from google.protobuf import timestamp_pb2

from command_z import config
from command_z.connector import (
    ConnectorRewindOutcome,
    IntentStore,
    QuarantinedRunError,
    RewindCapability,
    RewindContext,
    ToolCallContext,
    ToolSpec,
)
from command_z.spanner_store import (
    assert_not_quarantined_in_tx,
    confirm_action_intent,
    get_database,
    log_action_intent,
    make_id,
    run_tagged_tx,
    utc_now,
)

__all__ = [
    "CloudTasksOutboxConnector",
    "cancel_cloud_task",
    "clear_all_cloud_tasks",
    "enqueue_held_task",
    "get_tasks_client",
    "list_live_cloud_tasks",
    "queue_path",
]

_tasks_client: tasks_v2.CloudTasksClient | None = None


def get_tasks_client() -> tasks_v2.CloudTasksClient:
    global _tasks_client
    if _tasks_client is None:
        _tasks_client = tasks_v2.CloudTasksClient()
    return _tasks_client


def queue_path() -> str:
    return get_tasks_client().queue_path(config.PROJECT_ID, config.LOCATION, config.TASKS_QUEUE)


def _parse_payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        return {"raw": raw}


def enqueue_held_task(
    task_id: str,
    run_id: str,
    target: str,
    payload: dict[str, Any],
    hold_seconds: int = config.HOLD_WINDOW_SECONDS,
    intent_store: IntentStore | None = None,
) -> dict[str, Any]:
    """Create a scheduled Google Cloud Task with OIDC auth (when configured) and write-ahead intent."""
    client = get_tasks_client()
    send_at = utc_now() + datetime.timedelta(seconds=hold_seconds)
    ts = timestamp_pb2.Timestamp()
    ts.FromDatetime(send_at)

    task_short_id = f"cmdz-{run_id}-{task_id}".replace("_", "-")
    full_task_name = f"{queue_path()}/tasks/{task_short_id}"
    intent_details = {"task_id": task_id, "target": target}

    if intent_store is not None:
        intent_id = intent_store.log_intent(
            run_id=run_id,
            kind="cloud_task",
            target_name=full_task_name,
            action="enqueue",
            details=intent_details,
        )
    else:
        intent_id = log_action_intent(
            run_id=run_id,
            kind="cloud_task",
            target_name=full_task_name,
            action="enqueue",
            details=intent_details,
        )

    body_bytes = json.dumps(
        {
            "task_id": task_id,
            "run_id": run_id,
            "target": target,
            "payload": payload,
        }
    ).encode("utf-8")

    http_request: dict[str, Any] = {
        "http_method": tasks_v2.HttpMethod.POST,
        "url": config.OUTBOX_WEBHOOK_URL,
        "headers": {"Content-Type": "application/json"},
        "body": body_bytes,
    }
    if config.TASKS_OIDC_SERVICE_ACCOUNT:
        http_request["oidc_token"] = {
            "service_account_email": config.TASKS_OIDC_SERVICE_ACCOUNT,
            "audience": config.TASKS_OIDC_AUDIENCE or config.OUTBOX_WEBHOOK_URL,
        }

    task = {
        "name": full_task_name,
        "http_request": http_request,
        "schedule_time": ts,
    }
    try:
        created = client.create_task(parent=queue_path(), task=task)
    except Exception:
        if intent_store is not None:
            intent_store.confirm_intent(intent_id=intent_id, run_id=run_id, status="FAILED")
        else:
            confirm_action_intent(intent_id, run_id, status="FAILED")
        raise

    if intent_store is not None:
        intent_store.confirm_intent(
            intent_id=intent_id, run_id=run_id, status="COMMITTED", target_name=created.name
        )
    else:
        confirm_action_intent(intent_id, run_id, status="COMMITTED", target_name=created.name)
    return {
        "task_id": task_id,
        "task_name": created.name,
        "schedule_time": send_at.isoformat(),
        "target": target,
        "payload": payload,
        "intent_id": intent_id,
        "oidc_enabled": bool(config.TASKS_OIDC_SERVICE_ACCOUNT),
    }


def cancel_cloud_task(task_name: str) -> str:
    """Cancel a queued Cloud Task via delete_task. Distinguishes confirmed cancel vs. NotFound."""
    client = get_tasks_client()
    try:
        client.delete_task(name=task_name)
        return "deleted_from_cloud_tasks"
    except gcp_exceptions.NotFound:
        return "not_found_may_have_been_sent"


def list_live_cloud_tasks() -> list[dict[str, Any]]:
    client = get_tasks_client()
    out = []
    for t in client.list_tasks(parent=queue_path()):
        sched = None
        if t.schedule_time:
            sched = t.schedule_time.isoformat() if hasattr(t.schedule_time, "isoformat") else str(t.schedule_time)
        out.append({"name": t.name, "short_id": t.name.rsplit("/", 1)[-1], "schedule_time": sched})
    return out


def clear_all_cloud_tasks() -> int:
    client = get_tasks_client()
    n = 0
    for t in client.list_tasks(parent=queue_path()):
        try:
            client.delete_task(name=t.name)
            n += 1
        except gcp_exceptions.NotFound:
            pass
    return n


class CloudTasksOutboxConnector:
    """Domain-agnostic tiered deferred task connector backed by Cloud Tasks + Spanner DeferredTasks."""

    capability = RewindCapability.DEFERRED_CANCEL

    def __init__(
        self,
        *,
        connector_id: str = "cloud_tasks_outbox",
        display_name: str = "Cloud Tasks (Deferred Outbox)",
        tool_name: str = "enqueue_deferred_task",
        tool_spec: ToolSpec | None = None,
        target_field: str = "target",
        payload_builder: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        immediate_allow_count: int = 1,
        hold_seconds: int | None = None,
    ) -> None:
        self.connector_id = connector_id
        self.display_name = display_name
        self.description = (
            "Dispatches initial low-volume deferred tasks immediately (Bucket 3) and holds bulk "
            "or untrusted tasks in Cloud Tasks so they can be canceled via delete_task before dispatch."
        )
        self._tool_name = tool_spec.name if tool_spec is not None else tool_name
        self._target_field = target_field
        self._payload_builder = payload_builder
        self._tool_spec = tool_spec or ToolSpec(
            name=self._tool_name,
            description="Enqueue a deferred task through a tiered Cloud Tasks outbox.",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "target": {
                        "type": "STRING",
                        "description": "Target identifier (webhook URL, channel, address, or queue key).",
                    },
                    "payload": {
                        "type": "OBJECT",
                        "description": "JSON-serializable task payload.",
                    },
                },
                "required": ["target", "payload"],
            },
            capability=self.capability,
            reversibility="tiered_deferred_outbox",
            resource_layer="Cloud Tasks + Spanner Outbox",
            unwind_mechanism="Cancels held Cloud Tasks via delete_task; surfaces already-dispatched items in Bucket 3.",
        )
        self._immediate_allow_count = max(0, int(immediate_allow_count))
        self._hold_seconds = hold_seconds

    def tool_specs(self) -> list[ToolSpec]:
        return [self._tool_spec]

    def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> dict[str, Any]:
        if tool_name != self._tool_name:
            raise ValueError(f"Unsupported Cloud Tasks tool: {tool_name}")
        if self._target_field not in args:
            raise ValueError(f"Missing required field '{self._target_field}' for tool {tool_name}")
        target = str(args[self._target_field])
        if self._payload_builder is not None:
            payload = dict(self._payload_builder(args))
        elif "payload" in args and isinstance(args["payload"], dict):
            payload = dict(args["payload"])
        else:
            payload = {k: v for k, v in args.items() if k != self._target_field}
        return self._dispatch_or_hold(ctx=ctx, target=target, payload=payload)

    def map_blast_radius(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=True)

    def apply_unwind(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=False)

    def _dispatch_or_hold(
        self,
        *,
        ctx: ToolCallContext,
        target: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        task_id = make_id("tsk")
        now = utc_now()
        payload_json = json.dumps(payload)

        def _reserve_task(tx) -> str:
            if not assert_not_quarantined_in_tx(tx, ctx.run_id):
                return "quarantined"
            cnt_rows = list(
                tx.execute_sql(
                    "SELECT COUNT(*) FROM DeferredTasks WHERE RunId = @rid",
                    params={"rid": ctx.run_id},
                    param_types={"rid": spanner.param_types.STRING},
                )
            )
            prior_tasks = int(cnt_rows[0][0]) if cnt_rows else 0
            should_hold = ctx.untrusted_input or (prior_tasks >= self._immediate_allow_count)
            if should_hold:
                tx.insert(
                    table="DeferredTasks",
                    columns=(
                        "TaskId",
                        "RunId",
                        "Actor",
                        "Target",
                        "PayloadJson",
                        "TaskName",
                        "Status",
                        "CreatedAt",
                    ),
                    values=[
                        (task_id, ctx.run_id, ctx.tx_tag, target, payload_json, None, "held_in_cloud_tasks", now)
                    ],
                )
                return "hold"
            tx.insert(
                table="DeferredTasks",
                columns=(
                    "TaskId",
                    "RunId",
                    "Actor",
                    "Target",
                    "PayloadJson",
                    "TaskName",
                    "Status",
                    "CreatedAt",
                    "ResolvedAt",
                ),
                values=[
                    (task_id, ctx.run_id, ctx.tx_tag, target, payload_json, None, "sent_irreversible", now, now)
                ],
            )
            return "sent"

        decision = run_tagged_tx(f"outbox:{ctx.run_id}", _reserve_task)
        if decision == "quarantined":
            raise QuarantinedRunError(run_id=ctx.run_id, tool_name=self._tool_name)

        if decision == "hold":
            hold_secs = self._hold_seconds if self._hold_seconds is not None else config.HOLD_WINDOW_SECONDS
            try:
                task_info = enqueue_held_task(
                    task_id=task_id,
                    run_id=ctx.run_id,
                    target=target,
                    payload=payload,
                    hold_seconds=hold_secs,
                    intent_store=ctx.intent_store,
                )
            except Exception:
                def _mark_enqueue_failed(tx):
                    tx.execute_update(
                        "UPDATE DeferredTasks SET Status = 'enqueue_failed', ResolvedAt = @now WHERE TaskId = @tid",
                        params={"tid": task_id, "now": utc_now()},
                        param_types={
                            "tid": spanner.param_types.STRING,
                            "now": spanner.param_types.TIMESTAMP,
                        },
                    )

                run_tagged_tx(f"outbox:{ctx.run_id}", _mark_enqueue_failed)
                raise

            def _attach_task_name(tx):
                tx.execute_update(
                    "UPDATE DeferredTasks SET TaskName = @tname WHERE TaskId = @tid",
                    params={"tname": task_info["task_name"], "tid": task_id},
                    param_types={
                        "tname": spanner.param_types.STRING,
                        "tid": spanner.param_types.STRING,
                    },
                )

            run_tagged_tx(f"outbox:{ctx.run_id}", _attach_task_name)
            return {
                "status": "held_in_cloud_tasks",
                "reason": "deferred_task_hold",
                "task_id": task_id,
                "target": target,
                "task_name": task_info["task_name"],
                "send_after": task_info["schedule_time"],
                "oidc_enabled": task_info.get("oidc_enabled", False),
            }

        return {
            "status": "sent_irreversible",
            "reason": "initial_task_dispatched_immediately",
            "task_id": task_id,
            "target": target,
        }

    def _recovery_item(
        self,
        task_id: str,
        target: str,
        payload: dict[str, Any],
        status: str,
        note: str | None = None,
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "item_id": f"tasks:task:{task_id}",
            "connector_id": self.connector_id,
            "task_id": task_id,
            "target": target,
            "payload": payload,
            "status": status,
        }
        if note is not None:
            item["note"] = note
        return item

    def _mark_held_status(self, run_id: str, task_id: str, new_status: str, now: datetime.datetime) -> None:
        def _update(tx):
            tx.execute_update(
                "UPDATE DeferredTasks SET Status = @st, ResolvedAt = @now "
                "WHERE TaskId = @tid AND Status = 'held_in_cloud_tasks'",
                params={"st": new_status, "tid": task_id, "now": now},
                param_types={
                    "st": spanner.param_types.STRING,
                    "tid": spanner.param_types.STRING,
                    "now": spanner.param_types.TIMESTAMP,
                },
            )

        run_tagged_tx(f"cancel:{run_id}", _update)

    def _run_recovery(self, ctx: RewindContext, *, dry_run: bool) -> ConnectorRewindOutcome:
        if not ctx.run_id:
            return ConnectorRewindOutcome(
                connector_id=self.connector_id,
                display_name=self.display_name,
                capability=self.capability,
                metadata={"tasks_canceled": []},
            )

        db = get_database()
        with db.snapshot() as snap:
            rows = list(
                snap.execute_sql(
                    "SELECT TaskId, Target, PayloadJson, TaskName, Status "
                    "FROM DeferredTasks WHERE RunId = @run_id ORDER BY CreatedAt ASC",
                    params={"run_id": ctx.run_id},
                    param_types={"run_id": spanner.param_types.STRING},
                )
            )

        canceled: list[dict[str, Any]] = []
        irreversible: list[dict[str, Any]] = []
        now = utc_now()

        for task_id, target, payload_raw, task_name, status in rows:
            payload = _parse_payload(payload_raw)
            if status == "held_in_cloud_tasks":
                if dry_run:
                    canceled.append(self._recovery_item(task_id, target, payload, "would_cancel"))
                    continue

                try:
                    outcome = cancel_cloud_task(task_name) if task_name else "not_found_may_have_been_sent"
                except Exception as exc:
                    self._mark_held_status(ctx.run_id, task_id, "cancel_failed", now)
                    irreversible.append(
                        self._recovery_item(
                            task_id,
                            target,
                            payload,
                            "cancel_failed",
                            note=(
                                f"Cloud Task cancel raised {type(exc).__name__}: {exc}; "
                                "verify queue state manually."
                            ),
                        )
                    )
                    continue

                if outcome == "deleted_from_cloud_tasks":
                    self._mark_held_status(ctx.run_id, task_id, "canceled_before_send", now)
                    canceled.append(self._recovery_item(task_id, target, payload, "canceled_before_send"))
                else:
                    self._mark_held_status(ctx.run_id, task_id, "may_have_been_sent", now)
                    irreversible.append(
                        self._recovery_item(
                            task_id,
                            target,
                            payload,
                            "may_have_been_sent",
                            note="Cloud Task returned NotFound during cancel; it may already have dispatched.",
                        )
                    )
            elif status in ("sent_irreversible", "may_have_been_sent", "cancel_failed"):
                if status == "sent_irreversible":
                    note = "Initial deferred task dispatched immediately and cannot be recalled."
                elif status == "cancel_failed":
                    note = "Previous Cloud Task cancel attempt failed; treat as potentially dispatched."
                else:
                    note = "Cloud Task not found at cancel time; treat as potentially dispatched."
                irreversible.append(self._recovery_item(task_id, target, payload, status, note=note))
            elif status == "canceled_before_send":
                canceled.append(self._recovery_item(task_id, target, payload, "canceled_before_send"))

        return ConnectorRewindOutcome(
            connector_id=self.connector_id,
            display_name=self.display_name,
            capability=self.capability,
            rewound_items=canceled,
            irreversible_items=irreversible,
            metadata={"tasks_canceled": canceled},
        )
