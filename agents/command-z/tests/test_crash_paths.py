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

"""Regression tests for crash-safe PENDING intents, GCS conflict checks, and report flags."""

from __future__ import annotations

import datetime
from typing import Any

from google.api_core import exceptions as gcp_exceptions
import pytest

from command_z import spanner_store
from command_z.connector import InMemoryIntentStore, RewindContext, ToolCallContext
from command_z.connectors import cloud_tasks as cloud_tasks_mod
from command_z.connectors import gcs as gcs_mod
from command_z.connectors.cloud_tasks import CloudTasksOutboxConnector
from command_z.connectors.gcs import GcsObjectConnector, gcs_restore_object
from command_z.connectors.rest_compensating import CompensatingRestConnector
from command_z.report import build_remediation_report


class _FakeBlob:
    """Lightweight fake GCS Blob supporting generation preconditions and versioning."""

    def __init__(
        self,
        bucket: _FakeVersionedBucket,
        name: str,
        *,
        generation: int | None = None,
        content: str = "",
        metadata: dict[str, str] | None = None,
    ) -> None:
        self._bucket = bucket
        self.name = name
        self.generation = generation
        self.content = content
        self.metadata = dict(metadata or {})

    def upload_from_string(
        self,
        data: str,
        *,
        content_type: str = "text/plain; charset=utf-8",
        if_generation_match: int | None = None,
    ) -> None:
        del content_type
        live = self._bucket.live.get(self.name)
        live_gen = live.generation if live is not None else None
        if if_generation_match is not None:
            expected = None if if_generation_match == 0 else int(if_generation_match)
            if live_gen != expected:
                raise gcp_exceptions.PreconditionFailed("generation mismatch on upload")
        new_gen = self._bucket.put_live(self.name, data, metadata=self.metadata)
        self.generation = new_gen
        self.content = data

    def delete(self, *, if_generation_match: int | None = None) -> None:
        if self.generation is not None and self._bucket.live.get(self.name) is not self:
            if (self.name, self.generation) not in self._bucket.versions:
                raise gcp_exceptions.NotFound("noncurrent object not found")
            blob = self._bucket.versions.pop((self.name, self.generation))
            self._bucket.soft_deleted[(self.name, self.generation)] = blob
            return

        live = self._bucket.live.get(self.name)
        if live is None:
            raise gcp_exceptions.NotFound("live object not found")
        if if_generation_match is not None and live.generation != int(if_generation_match):
            raise gcp_exceptions.PreconditionFailed("generation mismatch on delete")
        self._bucket.live.pop(self.name)


class _FakeVersionedBucket:
    """Lightweight fake versioned GCS Bucket for offline gcs_restore_object tests."""

    def __init__(self, name: str = "test-bucket") -> None:
        self.name = name
        self._next_gen = 1
        self.live: dict[str, _FakeBlob] = {}
        self.versions: dict[tuple[str, int], _FakeBlob] = {}
        self.soft_deleted: dict[tuple[str, int], _FakeBlob] = {}
        self.mutation_calls: list[str] = []

    def put_live(
        self,
        name: str,
        content: str,
        *,
        generation: int | None = None,
        metadata: dict[str, str] | None = None,
    ) -> int:
        gen = generation if generation is not None else self._next_gen
        if gen >= self._next_gen:
            self._next_gen = gen + 1
        blob = _FakeBlob(self, name, generation=gen, content=content, metadata=metadata)
        self.live[name] = blob
        self.versions[(name, gen)] = blob
        return gen

    def blob(self, object_name: str, generation: int | None = None) -> _FakeBlob:
        return _FakeBlob(self, object_name, generation=generation)

    def get_blob(self, object_name: str, generation: int | None = None) -> _FakeBlob | None:
        if generation is None:
            return self.live.get(object_name)
        return self.versions.get((object_name, int(generation)))

    def copy_blob(
        self,
        blob: _FakeBlob,
        destination_bucket: _FakeVersionedBucket,
        *,
        new_name: str,
        source_generation: int,
        if_generation_match: int | None = None,
    ) -> _FakeBlob:
        self.mutation_calls.append(f"copy_blob:{new_name}")
        live = destination_bucket.live.get(new_name)
        live_gen = live.generation if live is not None else None
        if if_generation_match is not None:
            expected = None if if_generation_match == 0 else int(if_generation_match)
            if live_gen != expected:
                raise gcp_exceptions.PreconditionFailed("generation mismatch on copy_blob")
        src = self.versions.get((blob.name, int(source_generation)))
        if src is None:
            raise gcp_exceptions.NotFound("source generation not found")
        new_gen = destination_bucket.put_live(new_name, src.content, metadata=src.metadata)
        return destination_bucket.live[new_name]

    def restore_blob(
        self,
        object_name: str,
        *,
        generation: int,
        if_generation_match: int | None = None,
    ) -> _FakeBlob:
        self.mutation_calls.append(f"restore_blob:{object_name}")
        live = self.live.get(object_name)
        live_gen = live.generation if live is not None else None
        if if_generation_match is not None:
            expected = None if if_generation_match == 0 else int(if_generation_match)
            if live_gen != expected:
                raise gcp_exceptions.PreconditionFailed("generation mismatch on restore_blob")
        sd = self.soft_deleted.pop((object_name, int(generation)), None)
        if sd is None:
            raise gcp_exceptions.NotFound("soft-deleted generation not found")
        self.put_live(object_name, sd.content, metadata=sd.metadata)
        return self.live[object_name]


def _make_ctx(store: InMemoryIntentStore, *, run_id: str, dry_run: bool) -> RewindContext:
    return RewindContext(
        run_id=run_id,
        target_tag=f"run:{run_id}",
        rewind_tag=f"rewind:{run_id}",
        window_start=datetime.datetime.now(datetime.timezone.utc),
        dry_run=dry_run,
        intent_store=store,
    )


def test_gcs_pending_overwrite_routes_to_bucket3_and_leaves_human_upload_intact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket = _FakeVersionedBucket()
    bucket.put_live("doc.txt", "original", generation=1)
    # Human uploads a newer version while agent crashed with PENDING overwrite intent
    bucket.put_live("doc.txt", "human-edit", generation=2)
    monkeypatch.setattr(gcs_mod, "get_bucket", lambda _name=None: bucket)

    store = InMemoryIntentStore()
    store.log_intent(
        run_id="run-gcs-pending",
        kind="gcs",
        target_name="doc.txt",
        action="overwrite",
        pre_generation=1,
    )

    conn = GcsObjectConnector()
    dry_out = conn.map_blast_radius(_make_ctx(store, run_id="run-gcs-pending", dry_run=True))
    assert dry_out.rewound_items == []
    assert len(dry_out.irreversible_items) == 1
    assert dry_out.irreversible_items[0]["status"] == "outcome_unknown"
    assert dry_out.irreversible_items[0]["kind"] == "pending_outcome_unknown"
    assert bucket.live["doc.txt"].content == "human-edit"

    apply_out = conn.apply_unwind(_make_ctx(store, run_id="run-gcs-pending", dry_run=False))
    assert apply_out.rewound_items == []
    assert len(apply_out.irreversible_items) == 1
    assert apply_out.irreversible_items[0]["status"] == "outcome_unknown"
    assert bucket.live["doc.txt"].content == "human-edit"
    assert bucket.mutation_calls == []


def test_gcs_restore_object_refuses_overwrite_without_new_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket = _FakeVersionedBucket()
    bucket.put_live("doc.txt", "v1", generation=1)
    bucket.put_live("doc.txt", "human-v2", generation=2)
    monkeypatch.setattr(gcs_mod, "get_bucket", lambda _name=None: bucket)

    res = gcs_restore_object(
        object_name="doc.txt",
        action="overwrite",
        pre_generation=1,
        new_generation=None,
    )
    assert res["status"] in ("conflict", "error")
    assert bucket.live["doc.txt"].content == "human-v2"
    assert bucket.live["doc.txt"].generation == 2


def test_rest_pending_followed_by_committed_routes_to_bucket3_and_replays_cleanly() -> None:
    remote = {"rec-1": {"status": "closed", "etag": "v2"}}
    comp_calls: list[str] = []

    conn = CompensatingRestConnector(
        connector_id="ticketing",
        tool_name="update_ticket",
        fetch_fn=lambda rid: dict(remote[rid]),
        mutate_fn=lambda rid, upd: dict(remote[rid]),
        compensate_fn=lambda rid, pre, etag: (comp_calls.append(rid), dict(pre))[1],
    )

    store = InMemoryIntentStore()
    store.log_intent(
        run_id="run-rest-mixed",
        kind="compensating:ticketing",
        target_name="rec-1",
        action="update_ticket",
        details={"pre_state": {"status": "open", "etag": "v1"}},
    )
    iid2 = store.log_intent(
        run_id="run-rest-mixed",
        kind="compensating:ticketing",
        target_name="rec-1",
        action="update_ticket",
        details={"pre_state": {"status": "open", "etag": "v1"}},
    )
    store.confirm_intent(
        intent_id=iid2,
        run_id="run-rest-mixed",
        status="COMMITTED",
        details={
            "pre_state": {"status": "open", "etag": "v1"},
            "after_state": {"status": "closed", "etag": "v2"},
            "expected_after_etag": "v2",
        },
    )

    dry_out = conn.map_blast_radius(_make_ctx(store, run_id="run-rest-mixed", dry_run=True))
    assert dry_out.rewound_items == []
    assert len(dry_out.irreversible_items) == 1
    assert dry_out.irreversible_items[0]["status"] == "outcome_unknown"
    assert comp_calls == []

    apply1 = conn.apply_unwind(_make_ctx(store, run_id="run-rest-mixed", dry_run=False))
    assert apply1.rewound_items == []
    assert len(apply1.irreversible_items) == 1
    assert apply1.irreversible_items[0]["status"] == "outcome_unknown"
    assert comp_calls == []
    assert remote["rec-1"]["status"] == "closed"

    apply2 = conn.apply_unwind(_make_ctx(store, run_id="run-rest-mixed", dry_run=False))
    assert apply2.rewound_items == []
    assert len(apply2.irreversible_items) == 1
    assert apply2.irreversible_items[0]["status"] == "outcome_unknown"
    assert comp_calls == []


def test_gcs_dry_run_checks_live_conflicts_and_leaves_clean_object_unmutated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket = _FakeVersionedBucket()
    bucket.put_live("conflict.txt", "orig", generation=1)
    bucket.put_live("conflict.txt", "agent-edit", generation=2)
    bucket.put_live("conflict.txt", "human-edit", generation=3)

    bucket.put_live("clean.txt", "orig-clean", generation=10)
    bucket.put_live("clean.txt", "agent-clean", generation=11)
    monkeypatch.setattr(gcs_mod, "get_bucket", lambda _name=None: bucket)

    store = InMemoryIntentStore()
    id_conflict = store.log_intent(
        run_id="run-gcs-dry",
        kind="gcs",
        target_name="conflict.txt",
        action="overwrite",
        pre_generation=1,
    )
    store.confirm_intent(intent_id=id_conflict, run_id="run-gcs-dry", status="COMMITTED", new_generation=2)

    id_clean = store.log_intent(
        run_id="run-gcs-dry",
        kind="gcs",
        target_name="clean.txt",
        action="overwrite",
        pre_generation=10,
    )
    store.confirm_intent(intent_id=id_clean, run_id="run-gcs-dry", status="COMMITTED", new_generation=11)

    conn = GcsObjectConnector()
    out = conn.map_blast_radius(_make_ctx(store, run_id="run-gcs-dry", dry_run=True))

    assert len(out.conflicts) == 1
    assert out.conflicts[0]["keys"]["object_name"] == "conflict.txt"
    assert len(out.rewound_items) == 1
    assert out.rewound_items[0]["object_name"] == "clean.txt"
    assert out.rewound_items[0]["status"] == "would_restore"
    assert bucket.live["conflict.txt"].content == "human-edit"
    assert bucket.live["clean.txt"].content == "agent-clean"
    assert bucket.mutation_calls == []
    # dry_run must not mark COMMITTED intents as REWOUND
    assert [it["status"] for it in store.load_intents("run-gcs-dry")] == ["COMMITTED", "COMMITTED"]


def test_gcs_create_already_absent_and_pending_create_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket = _FakeVersionedBucket()
    monkeypatch.setattr(gcs_mod, "get_bucket", lambda _name=None: bucket)

    store = InMemoryIntentStore()
    id_created = store.log_intent(
        run_id="run-gcs-create",
        kind="gcs",
        target_name="gone.txt",
        action="create",
        pre_generation=None,
    )
    store.confirm_intent(intent_id=id_created, run_id="run-gcs-create", status="COMMITTED", new_generation=2)

    store.log_intent(
        run_id="run-gcs-create",
        kind="gcs",
        target_name="crashed.txt",
        action="create",
        pre_generation=None,
    )

    conn = GcsObjectConnector()
    dry_out = conn.map_blast_radius(_make_ctx(store, run_id="run-gcs-create", dry_run=True))
    assert len(dry_out.rewound_items) == 1
    assert dry_out.rewound_items[0]["object_name"] == "gone.txt"
    assert dry_out.rewound_items[0]["status"] == "already_absent"
    assert len(dry_out.irreversible_items) == 1
    assert dry_out.irreversible_items[0]["resource_id"] == "crashed.txt"
    assert dry_out.irreversible_items[0]["status"] == "outcome_unknown"

    apply_out = conn.apply_unwind(_make_ctx(store, run_id="run-gcs-create", dry_run=False))
    assert len(apply_out.rewound_items) == 1
    assert apply_out.rewound_items[0]["object_name"] == "gone.txt"
    assert apply_out.rewound_items[0]["status"] == "already_absent"
    assert len(apply_out.irreversible_items) == 1
    assert apply_out.irreversible_items[0]["resource_id"] == "crashed.txt"
    assert apply_out.irreversible_items[0]["status"] == "outcome_unknown"


def test_gcs_connector_passes_custom_bucket_name_on_dry_run_and_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket = _FakeVersionedBucket(name="custom-bucket")
    bucket.put_live("notes.txt", "v1", generation=1)
    bucket.put_live("notes.txt", "v2", generation=2)
    seen_buckets: list[str | None] = []

    def _get_bucket(bucket_name: str | None = None) -> _FakeVersionedBucket:
        seen_buckets.append(bucket_name)
        return bucket

    monkeypatch.setattr(gcs_mod, "get_bucket", _get_bucket)

    store = InMemoryIntentStore()
    iid = store.log_intent(
        run_id="run-custom-bkt",
        kind="gcs",
        target_name="notes.txt",
        action="overwrite",
        pre_generation=1,
    )
    store.confirm_intent(intent_id=iid, run_id="run-custom-bkt", status="COMMITTED", new_generation=2)

    conn = GcsObjectConnector(bucket_name="custom-bucket")
    conn.map_blast_radius(_make_ctx(store, run_id="run-custom-bkt", dry_run=True))
    assert seen_buckets == ["custom-bucket"]

    seen_buckets.clear()
    conn.apply_unwind(_make_ctx(store, run_id="run-custom-bkt", dry_run=False))
    assert seen_buckets == ["custom-bucket"]
    assert bucket.live["notes.txt"].content == "v1"


def test_report_turn_n_plus_1_blocked_reflects_quarantine_state_only() -> None:
    rep_active = build_remediation_report(
        run_id="run-active-1",
        target_tag="run:run-active-1",
        rewind_tag="rewind:run-active-1",
        dry_run=False,
        elapsed_ms=5,
        connector_outcomes=[],
        run_meta={"status": "active", "scanner_verdict": {"flagged": False}},
    )
    assert rep_active["anomaly_handoff"]["quarantine"]["turn_n_plus_1_blocked"] is False

    rep_flagged = build_remediation_report(
        run_id="run-flagged-1",
        target_tag="run:run-flagged-1",
        rewind_tag="rewind:run-flagged-1",
        dry_run=True,
        elapsed_ms=5,
        connector_outcomes=[],
        run_meta={"status": "active", "scanner_verdict": {"flagged": True}},
    )
    assert rep_flagged["anomaly_handoff"]["quarantine"]["turn_n_plus_1_blocked"] is True

    rep_quarantined = build_remediation_report(
        run_id="run-quar-1",
        target_tag="run:run-quar-1",
        rewind_tag="rewind:run-quar-1",
        dry_run=False,
        elapsed_ms=5,
        connector_outcomes=[],
        run_meta={"status": "quarantined", "scanner_verdict": {"flagged": False}},
    )
    assert rep_quarantined["anomaly_handoff"]["quarantine"]["turn_n_plus_1_blocked"] is True


def test_mark_run_quarantined_inserts_unregistered_run_and_preserves_rewound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs_table: dict[str, dict[str, Any]] = {
        "run-rewound": {"Status": "rewound"},
    }

    class _FakeSpannerTx:
        def execute_update(self, sql: str, params: dict[str, Any], param_types: Any = None) -> int:
            del sql, param_types
            rid = params["run_id"]
            row = runs_table.get(rid)
            if row and row["Status"] != "rewound":
                row["Status"] = params["st"]
                return 1
            return 0

        def execute_sql(self, sql: str, params: dict[str, Any], param_types: Any = None):
            del sql, param_types
            rid = params["run_id"]
            row = runs_table.get(rid)
            return [(row["Status"],)] if row else []

        def insert(self, table: str, columns: tuple[str, ...], values: list[tuple[Any, ...]]) -> None:
            assert table == "AgentRuns"
            for vals in values:
                rec = dict(zip(columns, vals))
                assert set(columns) >= {"RunId", "Scenario", "TaskPrompt", "Status", "UntrustedInput", "StartedAt"}
                assert rec["RunId"] not in runs_table
                runs_table[rec["RunId"]] = rec

    class _FakeSnapshot:
        def __enter__(self):
            return _FakeSpannerTx()

        def __exit__(self, *args: Any) -> None:
            return None

    class _FakeDb:
        def snapshot(self) -> _FakeSnapshot:
            return _FakeSnapshot()

    monkeypatch.setattr(spanner_store, "get_database", lambda: _FakeDb())
    monkeypatch.setattr(spanner_store, "run_tagged_tx", lambda _tag, fn: fn(_FakeSpannerTx()))

    spanner_store.mark_run_quarantined("run-unregistered", reason="burst delete", status="quarantined")
    assert runs_table["run-unregistered"]["Status"] == "quarantined"
    assert spanner_store.is_run_quarantined("run-unregistered") is True

    spanner_store.mark_run_quarantined("run-rewound", reason="late scan", status="quarantined")
    assert runs_table["run-rewound"]["Status"] == "rewound"


def test_orchestrator_on_report_callback_receives_three_bucket_report() -> None:
    """on_report receives the finished 3-bucket report for custom routing or notifications."""
    from command_z.connector import ConnectorRegistry, RewindCapability, ToolSpec
    from command_z.connectors.audit_only import AuditOnlyConnector
    from command_z.gateway import execute_gateway_tool
    from command_z.orchestrator import orchestrate_connector_rewind

    payout_conn = AuditOnlyConnector(
        connector_id="payout_api",
        display_name="External Payout API",
        tool_spec=ToolSpec(
            name="send_payout",
            description="Send an irreversible external payout.",
            parameters={"type": "OBJECT", "properties": {"resource_id": {"type": "STRING"}}},
            capability=RewindCapability.AUDIT_ONLY,
            reversibility="irreversible_external_saas",
            resource_layer="Payout API",
            unwind_mechanism="Surface receipt in Bucket 3.",
        ),
        execute_fn=lambda args, _ctx: {"receipt_id": f"pay_{args['resource_id']}"},
    )
    registry = ConnectorRegistry([payout_conn])
    store = InMemoryIntentStore()
    execute_gateway_tool(
        run_id="run-notify",
        tool_name="send_payout",
        args={"resource_id": "vendor_99"},
        registry=registry,
        intent_store=store,
        quarantine_checker=lambda _r: False,
    )

    received: list[dict[str, Any]] = []
    report = orchestrate_connector_rewind(
        registry=registry,
        intent_store=store,
        target_tag="run:run-notify",
        window_start=datetime.datetime.now(datetime.timezone.utc),
        run_id="run-notify",
        dry_run=True,
        on_report=received.append,
    )

    assert len(received) == 1
    assert received[0] is report
    assert received[0]["run_id"] == "run-notify"
    irrev = received[0]["buckets"]["irreversible"]
    assert len(irrev) == 1
    assert irrev[0]["resource_id"] == "pay_vendor_99"


def test_domain_enricher_supports_in_place_none_return() -> None:
    """In-place domain_enricher returning None preserves report and renders custom rows."""
    from command_z.report import build_remediation_report

    def _enrich_in_place(rep: dict[str, Any], _outcomes: list[Any]) -> None:
        rep["custom_impact_rows"].append(("Orders Affected", "3"))

    report = build_remediation_report(
        run_id="run-enrich",
        target_tag="run:run-enrich",
        rewind_tag="rewind:run-enrich",
        dry_run=True,
        elapsed_ms=5,
        connector_outcomes=[],
        domain_enricher=_enrich_in_place,
    )
    assert "Orders Affected" in report["markdown_report"]



def test_cloud_tasks_outbox_non_email_recovery_and_cancel_exception_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deferred_rows: list[dict[str, Any]] = []

    class _FakeDeferredTx:
        def execute_sql(self, sql: str, params: dict[str, Any], param_types: Any = None):
            del param_types
            if "FROM AgentRuns" in sql:
                return [("active",)]
            if "SELECT COUNT(*) FROM DeferredTasks" in sql:
                rid = params["rid"]
                return [(sum(1 for r in deferred_rows if r["RunId"] == rid),)]
            if "FROM DeferredTasks WHERE RunId = @run_id" in sql:
                rid = params["run_id"]
                return [
                    (r["TaskId"], r["Target"], r["PayloadJson"], r["TaskName"], r["Status"])
                    for r in deferred_rows
                    if r["RunId"] == rid
                ]
            raise AssertionError(f"Unexpected SQL: {sql}")

        def insert(self, table: str, columns: tuple[str, ...], values: list[tuple[Any, ...]]) -> None:
            assert table == "DeferredTasks"
            for vals in values:
                rec = dict(zip(columns, vals))
                rec.setdefault("ResolvedAt", None)
                deferred_rows.append(rec)

        def execute_update(self, sql: str, params: dict[str, Any], param_types: Any = None) -> int:
            del param_types
            tid = params["tid"]
            for r in deferred_rows:
                if r["TaskId"] != tid:
                    continue
                if "SET TaskName = @tname" in sql:
                    r["TaskName"] = params["tname"]
                    return 1
                if "SET Status = @st" in sql and r["Status"] == "held_in_cloud_tasks":
                    r["Status"] = params["st"]
                    r["ResolvedAt"] = params["now"]
                    return 1
                if "SET Status = 'enqueue_failed'" in sql:
                    r["Status"] = "enqueue_failed"
                    r["ResolvedAt"] = params["now"]
                    return 1
            return 0

    class _FakeSnapshot:
        def __enter__(self):
            return _FakeDeferredTx()

        def __exit__(self, *args: Any) -> None:
            return None

    class _FakeDb:
        def snapshot(self) -> _FakeSnapshot:
            return _FakeSnapshot()

    class _FakeCreatedTask:
        def __init__(self, name: str) -> None:
            self.name = name

    deleted_tasks: list[str] = []
    fail_task_names: set[str] = set()
    not_found_task_names: set[str] = set()

    class _FakeTasksClient:
        def queue_path(self, project: str, location: str, queue: str) -> str:
            return f"projects/{project or 'test-proj'}/locations/{location}/queues/{queue}"

        def create_task(self, *, parent: str, task: dict[str, Any]) -> _FakeCreatedTask:
            del parent
            return _FakeCreatedTask(task["name"])

        def delete_task(self, *, name: str) -> None:
            if name in fail_task_names:
                raise RuntimeError("transient Cloud Tasks RPC timeout")
            if name in not_found_task_names:
                raise gcp_exceptions.NotFound("task already dispatched")
            deleted_tasks.append(name)

    fake_client = _FakeTasksClient()
    monkeypatch.setattr(cloud_tasks_mod, "get_database", lambda: _FakeDb())
    monkeypatch.setattr(cloud_tasks_mod, "run_tagged_tx", lambda _tag, fn: fn(_FakeDeferredTx()))
    monkeypatch.setattr(cloud_tasks_mod, "get_tasks_client", lambda: fake_client)

    conn = CloudTasksOutboxConnector(immediate_allow_count=1, hold_seconds=120)
    store = InMemoryIntentStore()
    tool_ctx = ToolCallContext(run_id="run-hook-1", tx_tag="run:run-hook-1", intent_store=store)

    # 1st non-email call goes out immediately (Bucket 3 irreversible)
    r0 = conn.execute_tool(
        "enqueue_deferred_task",
        {"target": "https://hooks.example/alerts", "payload": {"channel": "#ops", "text": "deploy-0"}},
        tool_ctx,
    )
    assert r0["status"] == "sent_irreversible"
    assert r0["target"] == "https://hooks.example/alerts"

    # Next 3 calls are held in Cloud Tasks
    held_results = [
        conn.execute_tool(
            "enqueue_deferred_task",
            {"target": f"https://hooks.example/alerts/{i}", "payload": {"channel": "#ops", "text": f"deploy-{i}"}},
            tool_ctx,
        )
        for i in (1, 2, 3)
    ]
    assert all(r["status"] == "held_in_cloud_tasks" for r in held_results)
    fail_task_names.add(held_results[0]["task_name"])
    not_found_task_names.add(held_results[1]["task_name"])

    # Dry-run Blast Radius Map: 3 would_cancel, 1 sent_irreversible, zero delete_task calls
    dry_out = conn.map_blast_radius(_make_ctx(store, run_id="run-hook-1", dry_run=True))
    assert [x["status"] for x in dry_out.rewound_items] == ["would_cancel", "would_cancel", "would_cancel"]
    assert [x["status"] for x in dry_out.irreversible_items] == ["sent_irreversible"]
    assert dry_out.irreversible_items[0]["payload"] == {"channel": "#ops", "text": "deploy-0"}
    assert deleted_tasks == []

    # Apply unwind: task 1 raises RuntimeError -> cancel_failed (Bucket 3);
    # task 2 raises NotFound -> may_have_been_sent (Bucket 3);
    # task 3 still gets canceled cleanly -> canceled_before_send (Bucket 1)!
    apply_out = conn.apply_unwind(_make_ctx(store, run_id="run-hook-1", dry_run=False))
    assert [x["task_id"] for x in apply_out.rewound_items] == [held_results[2]["task_id"]]
    assert apply_out.rewound_items[0]["status"] == "canceled_before_send"
    assert deleted_tasks == [held_results[2]["task_name"]]

    irrev_by_id = {x["task_id"]: x for x in apply_out.irreversible_items}
    assert irrev_by_id[r0["task_id"]]["status"] == "sent_irreversible"
    assert irrev_by_id[held_results[0]["task_id"]]["status"] == "cancel_failed"
    assert "RuntimeError" in irrev_by_id[held_results[0]["task_id"]]["note"]
    assert irrev_by_id[held_results[1]["task_id"]]["status"] == "may_have_been_sent"

    # Markdown report renders generic target & note cleanly without email-specific keys
    rep = build_remediation_report(
        run_id="run-hook-1",
        target_tag="run:run-hook-1",
        rewind_tag="rewind:run-hook-1",
        dry_run=False,
        elapsed_ms=4,
        connector_outcomes=[apply_out],
    )
    assert "https://hooks.example/alerts/3" in rep["markdown_report"]
    assert "cancel_failed" in rep["markdown_report"]


