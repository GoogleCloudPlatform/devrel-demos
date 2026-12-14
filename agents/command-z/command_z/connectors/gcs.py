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

"""Cloud Storage helpers and RecoveryConnector (CONFLICT_SAFE_UNWIND).

Uses Object Versioning, 7-day Soft Delete, generation preconditions
(`if_generation_match`), and write-ahead intents so agent object mutations can
be attributed per run and unwound without clobbering newer human uploads.
"""

from __future__ import annotations

import concurrent.futures
import datetime
import inspect
from typing import Any, Callable

from google.api_core import exceptions as gcp_exceptions
from google.cloud import storage

from command_z import config
from command_z.connector import (
    ConnectorRewindOutcome,
    IntentStore,
    RewindCapability,
    RewindContext,
    ToolCallContext,
    ToolSpec,
)

__all__ = [
    "GcsObjectConnector",
    "assert_bucket_labeled",
    "assert_demo_bucket_safe",
    "gcs_delete_object",
    "gcs_get_live_generation",
    "gcs_list_live_files",
    "gcs_list_soft_deleted",
    "gcs_restore_object",
    "gcs_write_text",
    "get_bucket",
]

GcsToolExecutor = Callable[[str, dict[str, Any], ToolCallContext], dict[str, Any]]

_storage_client: storage.Client | None = None


def get_bucket(bucket_name: str | None = None) -> storage.Bucket:
    global _storage_client
    target_bucket = bucket_name or config.GCS_BUCKET
    if not target_bucket:
        raise RuntimeError("COMMAND_Z_GCS_BUCKET is not set (configure .env or env var).")
    if _storage_client is None:
        _storage_client = storage.Client(project=config.PROJECT_ID)
    return _storage_client.bucket(target_bucket)


def _log_intent(
    intent_store: IntentStore | None,
    *,
    run_id: str,
    kind: str,
    target_name: str,
    action: str,
    pre_generation: int | None = None,
) -> str:
    if intent_store is not None:
        return intent_store.log_intent(
            run_id=run_id,
            kind=kind,
            target_name=target_name,
            action=action,
            pre_generation=pre_generation,
        )
    from command_z.spanner_store import log_action_intent

    return log_action_intent(
        run_id=run_id,
        kind=kind,
        target_name=target_name,
        action=action,
        pre_generation=pre_generation,
    )


def _confirm_intent(
    intent_store: IntentStore | None,
    *,
    intent_id: str,
    run_id: str,
    status: str,
    new_generation: int | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    if intent_store is not None:
        intent_store.confirm_intent(
            intent_id=intent_id,
            run_id=run_id,
            status=status,
            new_generation=new_generation,
            details=details,
        )
        return
    from command_z.spanner_store import confirm_action_intent

    confirm_action_intent(
        intent_id,
        run_id,
        status=status,
        new_generation=new_generation,
        details=details,
    )


def gcs_get_live_generation(object_name: str, bucket_name: str | None = None) -> int | None:
    bucket = get_bucket(bucket_name)
    blob = bucket.get_blob(object_name)
    return int(blob.generation) if blob and blob.generation is not None else None


def gcs_write_text(
    object_name: str,
    content: str,
    actor_tag: str,
    enforce_precondition: bool = True,
    run_id: str | None = None,
    intent_store: IntentStore | None = None,
    bucket_name: str | None = None,
) -> dict[str, Any]:
    """Write text to GCS with generation precondition (if_generation_match) and write-ahead intent."""
    bucket = get_bucket(bucket_name)
    pre_gen = gcs_get_live_generation(object_name, bucket_name=bucket_name)
    action = "overwrite" if pre_gen is not None else "create"

    intent_id = None
    if run_id:
        intent_id = _log_intent(
            intent_store,
            run_id=run_id,
            kind="gcs",
            target_name=object_name,
            action=action,
            pre_generation=pre_gen,
        )

    blob = bucket.blob(object_name)
    blob.metadata = {"actor_tag": actor_tag}
    kwargs: dict[str, Any] = {"content_type": "text/plain; charset=utf-8"}
    if enforce_precondition:
        kwargs["if_generation_match"] = pre_gen if pre_gen is not None else 0

    try:
        blob.upload_from_string(content, **kwargs)
    except gcp_exceptions.PreconditionFailed:
        if intent_id and run_id:
            _confirm_intent(
                intent_store,
                intent_id=intent_id,
                run_id=run_id,
                status="FAILED_PRECONDITION",
            )
        raise

    new_gen = int(blob.generation)
    if intent_id and run_id:
        _confirm_intent(
            intent_store,
            intent_id=intent_id,
            run_id=run_id,
            status="COMMITTED",
            new_generation=new_gen,
        )

    return {
        "object_name": object_name,
        "action": action,
        "pre_generation": pre_gen,
        "new_generation": new_gen,
        "intent_id": intent_id,
    }


def gcs_delete_object(
    object_name: str,
    purge_noncurrent: bool = False,
    enforce_precondition: bool = True,
    run_id: str | None = None,
    intent_store: IntentStore | None = None,
    bucket_name: str | None = None,
) -> dict[str, Any]:
    """Delete live object (moves to noncurrent under Object Versioning) with generation precondition."""
    bucket = get_bucket(bucket_name)
    blob = bucket.get_blob(object_name)
    if not blob:
        return {"object_name": object_name, "action": "noop_missing", "pre_generation": None}

    pre_gen = int(blob.generation)
    action = "delete_and_purge" if purge_noncurrent else "delete"
    intent_id = None
    if run_id:
        intent_id = _log_intent(
            intent_store,
            run_id=run_id,
            kind="gcs",
            target_name=object_name,
            action=action,
            pre_generation=pre_gen,
        )

    try:
        del_kwargs = {"if_generation_match": pre_gen} if enforce_precondition else {}
        bucket.blob(object_name).delete(**del_kwargs)
        purged_to_soft_delete = False
        if purge_noncurrent:
            bucket.blob(object_name, generation=pre_gen).delete()
            purged_to_soft_delete = True
    except gcp_exceptions.PreconditionFailed:
        if intent_id and run_id:
            _confirm_intent(
                intent_store,
                intent_id=intent_id,
                run_id=run_id,
                status="FAILED_PRECONDITION",
            )
        raise

    if intent_id and run_id:
        _confirm_intent(
            intent_store,
            intent_id=intent_id,
            run_id=run_id,
            status="COMMITTED",
            details={"purged_to_soft_delete": purged_to_soft_delete},
        )

    return {
        "object_name": object_name,
        "action": action,
        "pre_generation": pre_gen,
        "new_generation": None,
        "purged_to_soft_delete": purged_to_soft_delete,
        "intent_id": intent_id,
    }


def gcs_restore_object(
    object_name: str,
    action: str,
    pre_generation: int | None,
    new_generation: int | None = None,
    bucket_name: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Restore a GCS object with conflict checks (including post-delete human re-uploads)."""
    bucket = get_bucket(bucket_name)
    current_live = bucket.get_blob(object_name)
    current_gen = int(current_live.generation) if current_live else None

    if action in ("delete", "delete_and_purge") and current_live is not None:
        return {
            "object_name": object_name,
            "status": "conflict",
            "reason": (
                f"File was re-uploaded after agent deleted it (live generation {current_gen}). "
                "Skipped restore to avoid overwriting newer file."
            ),
        }

    if action in ("create", "overwrite"):
        if new_generation is None:
            return {
                "object_name": object_name,
                "status": "conflict",
                "reason": (
                    "Missing post-write generation for write intent; "
                    "skipped restore to avoid overwriting newer file."
                ),
            }
        if action == "overwrite" and current_gen != new_generation:
            return {
                "object_name": object_name,
                "status": "conflict",
                "reason": (
                    f"Live generation changed after agent write ({new_generation} -> {current_gen}). "
                    "Skipped restore to avoid overwriting newer file."
                ),
            }
        if action == "create" and current_live is not None and current_gen != new_generation:
            return {
                "object_name": object_name,
                "status": "conflict",
                "reason": (
                    f"Live generation changed after agent create ({new_generation} -> {current_gen}). "
                    "Skipped restore to avoid overwriting newer file."
                ),
            }

    if pre_generation is None:
        if current_live is not None:
            if dry_run:
                return {
                    "object_name": object_name,
                    "status": "would_restore",
                    "method": "delete_agent_created_object",
                    "restored_from_generation": None,
                }
            try:
                current_live.delete(if_generation_match=current_gen)
            except gcp_exceptions.PreconditionFailed:
                return {
                    "object_name": object_name,
                    "status": "conflict",
                    "reason": "Concurrent file modification raced with agent-create delete.",
                }
            return {
                "object_name": object_name,
                "status": "rewound",
                "method": "delete_agent_created_object",
                "restored_from_generation": None,
            }
        return {
            "object_name": object_name,
            "status": "already_absent",
            "method": "already_absent",
        }

    target_match = current_gen if current_gen is not None else 0

    noncurrent = bucket.get_blob(object_name, generation=pre_generation)
    if noncurrent is not None:
        if dry_run:
            return {
                "object_name": object_name,
                "status": "would_restore",
                "method": "object_versioning_copy",
                "restored_from_generation": pre_generation,
            }
        try:
            copied = bucket.copy_blob(
                noncurrent,
                bucket,
                new_name=object_name,
                source_generation=pre_generation,
                if_generation_match=target_match,
            )
        except gcp_exceptions.PreconditionFailed:
            return {
                "object_name": object_name,
                "status": "conflict",
                "reason": "Concurrent file write raced with Object Versioning restore.",
            }
        return {
            "object_name": object_name,
            "status": "rewound",
            "method": "object_versioning_copy",
            "restored_from_generation": pre_generation,
            "live_generation": int(copied.generation),
        }

    if dry_run:
        return {
            "object_name": object_name,
            "status": "would_restore",
            "method": "soft_delete_restore",
            "restored_from_generation": pre_generation,
        }

    try:
        restored = bucket.restore_blob(
            object_name,
            generation=pre_generation,
            if_generation_match=target_match,
        )
        return {
            "object_name": object_name,
            "status": "rewound",
            "method": "soft_delete_restore",
            "restored_from_generation": pre_generation,
            "live_generation": int(restored.generation),
        }
    except gcp_exceptions.PreconditionFailed:
        return {
            "object_name": object_name,
            "status": "conflict",
            "reason": "Concurrent file write raced with Soft Delete restore.",
        }
    except gcp_exceptions.NotFound as exc:
        return {"object_name": object_name, "status": "error", "reason": str(exc)}


def gcs_list_live_files(bucket_name: str | None = None) -> list[dict[str, Any]]:
    bucket = get_bucket(bucket_name)
    items = []
    for blob in bucket.list_blobs():
        content = ""
        if blob.size and blob.size < 4096:
            try:
                content = blob.download_as_text()
            except Exception:
                content = ""
        items.append(
            {
                "name": blob.name,
                "generation": int(blob.generation),
                "size": blob.size or 0,
                "updated": blob.updated.isoformat() if blob.updated else None,
                "actor_tag": (blob.metadata or {}).get("actor_tag", ""),
                "preview": content[:240],
            }
        )
    return sorted(items, key=lambda x: x["name"])


def gcs_list_soft_deleted(
    since: datetime.datetime | None = None,
    bucket_name: str | None = None,
) -> list[dict[str, Any]]:
    bucket = get_bucket(bucket_name)
    items = []
    for blob in bucket.list_blobs(soft_deleted=True):
        sd_time = blob.soft_delete_time
        if since and sd_time and sd_time < since:
            continue
        items.append(
            {
                "name": blob.name,
                "generation": int(blob.generation),
                "soft_delete_time": sd_time.isoformat() if sd_time else None,
                "hard_delete_time": blob.hard_delete_time.isoformat() if blob.hard_delete_time else None,
            }
        )
    return items


def assert_bucket_labeled(
    label_key: str = "command-z-demo",
    label_value: str = "true",
    bucket_name: str | None = None,
) -> None:
    """Fail closed before destructive operations unless the bucket carries an opt-in label."""
    if config.ALLOW_UNLABELED_RESET:
        return
    bucket = get_bucket(bucket_name)
    bucket.reload()
    labels = bucket.labels or {}
    if labels.get(label_key) != label_value:
        raise RuntimeError(
            f"Refusing destructive demo reset: bucket 'gs://{bucket.name}' is missing label "
            f"'{label_key}={label_value}'. Provision a dedicated demo bucket with provision.sh "
            "or explicitly set COMMAND_Z_ALLOW_UNLABELED_RESET=true."
        )


def assert_demo_bucket_safe() -> None:
    """Verify the configured bucket carries `command-z-demo=true` before demo resets."""
    assert_bucket_labeled("command-z-demo", "true")


def _default_gcs_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="write_gcs_object",
            description="Write or overwrite a text object in Cloud Storage with generation preconditions.",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "object_name": {"type": "STRING"},
                    "content": {"type": "STRING"},
                },
                "required": ["object_name", "content"],
            },
            capability=RewindCapability.CONFLICT_SAFE_UNWIND,
            reversibility="reversible_versioned_storage",
            resource_layer="Cloud Storage",
            unwind_mechanism="Write-ahead generation intent + if_generation_match Object Versioning copy.",
        ),
        ToolSpec(
            name="delete_gcs_object",
            description="Delete an object in Cloud Storage (recoverable via Object Versioning or Soft Delete).",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "object_name": {"type": "STRING"},
                },
                "required": ["object_name"],
            },
            capability=RewindCapability.CONFLICT_SAFE_UNWIND,
            reversibility="reversible_versioned_storage",
            resource_layer="Cloud Storage",
            unwind_mechanism="Write-ahead generation intent + Object Versioning / 7-day Soft Delete restore.",
        ),
    ]


class GcsObjectConnector:
    """Reusable Cloud Storage connector using Object Versioning and 7-day Soft Delete."""

    capability = RewindCapability.CONFLICT_SAFE_UNWIND

    def __init__(
        self,
        *,
        connector_id: str = "cloud_storage",
        display_name: str = "Cloud Storage (Versioning + Soft Delete)",
        bucket_name: str | None = None,
        tools: list[ToolSpec] | None = None,
        tool_executor: GcsToolExecutor | None = None,
        restore_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.connector_id = connector_id
        self.display_name = display_name
        self.description = (
            "Logs write-ahead object generations before mutation and restores via precondition-checked "
            "Object Versioning copies or 7-day Soft Delete recovery."
        )
        self._bucket_name = bucket_name
        self._tools = list(tools) if tools is not None else _default_gcs_tools()
        self._tool_executor = tool_executor
        self._restore_fn = restore_fn or gcs_restore_object

    def tool_specs(self) -> list[ToolSpec]:
        return list(self._tools)

    def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> dict[str, Any]:
        if self._tool_executor is not None:
            return self._tool_executor(tool_name, args, ctx)
        if tool_name == "write_gcs_object":
            return gcs_write_text(
                str(args["object_name"]),
                str(args["content"]),
                actor_tag=ctx.tx_tag,
                enforce_precondition=True,
                run_id=ctx.run_id,
                intent_store=ctx.intent_store,
                bucket_name=self._bucket_name,
            )
        if tool_name == "delete_gcs_object":
            return gcs_delete_object(
                str(args["object_name"]),
                purge_noncurrent=False,
                enforce_precondition=True,
                run_id=ctx.run_id,
                intent_store=ctx.intent_store,
                bucket_name=self._bucket_name,
            )
        raise ValueError(f"Unsupported Cloud Storage tool: {tool_name}")

    def map_blast_radius(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=True)

    def apply_unwind(self, ctx: RewindContext) -> ConnectorRewindOutcome:
        return self._run_recovery(ctx, dry_run=False)

    def _invoke_restore(
        self,
        *,
        object_name: str,
        action: str,
        pre_generation: int | None,
        new_generation: int | None,
        dry_run: bool,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "object_name": object_name,
            "action": action,
            "pre_generation": pre_generation,
            "new_generation": new_generation,
        }
        sig = inspect.signature(self._restore_fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_varkw or "bucket_name" in sig.parameters:
            kwargs["bucket_name"] = self._bucket_name
        if has_varkw or "dry_run" in sig.parameters:
            kwargs["dry_run"] = dry_run
        return self._restore_fn(**kwargs)

    def _run_recovery(self, ctx: RewindContext, *, dry_run: bool) -> ConnectorRewindOutcome:
        touches: list[dict[str, Any]] = []
        intents_by_obj: dict[str, list[dict[str, Any]]] = {}
        already_rewound_objs: set[str] = set()
        pending_objs: set[str] = set()
        if ctx.run_id and ctx.intent_store is not None:
            raw_intents = ctx.intent_store.load_intents(ctx.run_id, kind="gcs")
            for it in raw_intents:
                if it["status"] in ("COMMITTED", "PENDING", "REWOUND"):
                    intents_by_obj.setdefault(it["target_name"], []).append(it)
            for obj_name, obj_intents in intents_by_obj.items():
                if all(it["status"] == "REWOUND" for it in obj_intents):
                    already_rewound_objs.add(obj_name)
                    continue
                if any(it["status"] == "PENDING" for it in obj_intents):
                    pending_objs.add(obj_name)
                    continue
                for it in obj_intents:
                    if it["status"] == "COMMITTED":
                        touches.append(
                            {
                                "object_name": it["target_name"],
                                "action": it["action"],
                                "pre_generation": it["pre_generation"],
                                "new_generation": it["new_generation"],
                            }
                        )
        if not touches and not already_rewound_objs and not pending_objs and ctx.run_meta and ctx.run_meta.get("touched_gcs"):
            touches = list(ctx.run_meta["touched_gcs"])

        if not touches and not already_rewound_objs and not pending_objs:
            return ConnectorRewindOutcome(
                connector_id=self.connector_id,
                display_name=self.display_name,
                capability=self.capability,
                metadata={"gcs_results": []},
            )

        earliest_by_obj: dict[str, dict[str, Any]] = {}
        latest_by_obj: dict[str, dict[str, Any]] = {}
        for item in touches:
            name = item["object_name"]
            if name not in earliest_by_obj:
                earliest_by_obj[name] = item
            latest_by_obj[name] = item

        gcs_results: list[dict[str, Any]] = [
            {
                "item_id": f"gcs:object:{name}",
                "connector_id": self.connector_id,
                "object_name": name,
                "status": "rewound",
                "method": "already_rewound_idempotent",
            }
            for name in sorted(already_rewound_objs)
        ]
        if earliest_by_obj:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                futs = [
                    pool.submit(
                        self._invoke_restore,
                        object_name=name,
                        action=latest_by_obj[name].get("action", "overwrite"),
                        pre_generation=first_touch.get("pre_generation"),
                        new_generation=latest_by_obj[name].get("new_generation"),
                        dry_run=dry_run,
                    )
                    for name, first_touch in earliest_by_obj.items()
                ]
                for f in futs:
                    res = dict(f.result())
                    res["connector_id"] = self.connector_id
                    res["item_id"] = f"gcs:object:{res['object_name']}"
                    gcs_results.append(res)

        rewound: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        irreversible: list[dict[str, Any]] = [
            {
                "item_id": f"gcs:pending:{name}",
                "connector_id": self.connector_id,
                "kind": "pending_outcome_unknown",
                "provider": "Cloud Storage",
                "resource_id": name,
                "status": "outcome_unknown",
                "note": (
                    f"Write-ahead intent for '{name}' remained PENDING (process crashed before "
                    "confirmation). Inspect live Cloud Storage object before restoring."
                ),
            }
            for name in sorted(pending_objs)
        ]
        for g in gcs_results:
            st = g.get("status")
            if st == "conflict":
                conflicts.append(
                    {
                        "conflict_id": f"conflict:CloudStorage:{g['object_name']}",
                        "connector_id": self.connector_id,
                        "table": "CloudStorage",
                        "keys": {"object_name": g["object_name"]},
                        "reason": g["reason"],
                        "recommended_action": (
                            f"Compare live Cloud Storage object '{g['object_name']}' against its noncurrent "
                            "generation before restoring."
                        ),
                    }
                )
            elif st == "error":
                irreversible.append(
                    {
                        "item_id": f"gcs:error:{g['object_name']}",
                        "connector_id": self.connector_id,
                        "kind": "gcs_restore_failed",
                        "provider": "Cloud Storage",
                        "resource_id": g["object_name"],
                        "status": "restore_failed",
                        "note": (
                            f"Cloud Storage restore failed for '{g['object_name']}': "
                            f"{g.get('reason', 'unknown error')}. "
                            "Verify object retention or restore manually from backup."
                        ),
                    }
                )
            elif st in ("rewound", "would_restore", "already_absent"):
                if not dry_run and ctx.run_id and ctx.intent_store is not None:
                    for it in intents_by_obj.get(g["object_name"], []):
                        if it["status"] != "REWOUND":
                            ctx.intent_store.confirm_intent(
                                intent_id=it["intent_id"],
                                run_id=ctx.run_id,
                                status="REWOUND",
                            )
                rewound.append(g)

        return ConnectorRewindOutcome(
            connector_id=self.connector_id,
            display_name=self.display_name,
            capability=self.capability,
            rewound_items=rewound,
            conflicts=conflicts,
            irreversible_items=irreversible,
            metadata={"gcs_results": gcs_results},
        )
