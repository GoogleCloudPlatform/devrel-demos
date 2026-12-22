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

"""Live GCP integration test suite for the optional Billing Demo.

Requires a dedicated demo Spanner database, labeled demo GCS bucket, and Cloud Tasks queue,
plus explicit opt-in via `COMMAND_Z_CONFIRM_LIVE_RESET=true`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from google.cloud import spanner

from command_z.connectors.cloud_tasks import (
    cancel_cloud_task,
    enqueue_held_task,
    list_live_cloud_tasks,
)
from command_z.connectors.gcs import gcs_delete_object, gcs_write_text, get_bucket
from command_z.orchestrator import compute_and_apply_rewind
from command_z.spanner_store import get_database, make_id, run_tagged_tx, utc_now
from examples.billing_demo.billing_connectors import build_billing_registry
from examples.billing_demo.billing_impact import enrich_billing_report
from examples.billing_demo.billing_store import DEFAULT_BILLING_POLICY
from examples.billing_demo.remediator_service.app import reset_demo_state


def _get_sub_seats(acc_id: str, sub_id: str) -> tuple[int, str] | None:
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT Seats, Status FROM Subscriptions WHERE AccountId=@a AND SubscriptionId=@s",
                params={"a": acc_id, "s": sub_id},
                param_types={"a": spanner.param_types.STRING, "s": spanner.param_types.STRING},
            )
        )
    return (int(rows[0][0]), rows[0][1]) if rows else None


def _get_account(acc_id: str) -> dict | None:
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT AccountId, CompanyName, PlanTier, Status, MrrCents FROM Accounts WHERE AccountId=@a",
                params={"a": acc_id},
                param_types={"a": spanner.param_types.STRING},
            )
        )
    if not rows:
        return None
    r = rows[0]
    return {"AccountId": r[0], "CompanyName": r[1], "PlanTier": r[2], "Status": r[3], "MrrCents": int(r[4])}


def _count_subs(acc_id: str) -> int:
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT COUNT(*) FROM Subscriptions WHERE AccountId=@a",
                params={"a": acc_id},
                param_types={"a": spanner.param_types.STRING},
            )
        )
    return int(rows[0][0])


def main() -> None:
    if os.environ.get("COMMAND_Z_CONFIRM_LIVE_RESET", "").strip().lower() != "true":
        raise SystemExit(
            "Refusing to mutate live demo resources without COMMAND_Z_CONFIRM_LIVE_RESET=true."
        )

    registry = build_billing_registry()

    print("\n0. Resetting live GCP billing demo state...")
    reset_demo_state()
    time.sleep(1.5)

    print("\n--- TEST 1: Human edits row BEFORE agent touches same row ---")
    t1_start = utc_now()
    run_tagged_tx(
        "human:northwind_upgrade",
        lambda tx: tx.execute_update(
            "UPDATE Subscriptions SET Seats = 18 WHERE AccountId='acc_pro_101' AND SubscriptionId='sub_101_core'"
        ),
    )
    run_tagged_tx(
        "run:t1_before",
        lambda tx: tx.execute_update(
            "UPDATE Subscriptions SET Seats = 0, Status = 'canceled' "
            "WHERE AccountId='acc_pro_101' AND SubscriptionId='sub_101_core'"
        ),
    )
    rep1 = compute_and_apply_rewind(
        registry=registry,
        target_tag="run:t1_before",
        window_start=t1_start,
        domain_enricher=enrich_billing_report,
    )
    assert _get_sub_seats("acc_pro_101", "sub_101_core") == (18, "active")
    print(f"  PASS: Preserved human 12 -> 18 upgrade ({rep1['elapsed_ms']}ms).")

    print("\n--- TEST 2: Parent conflict holds child Subscriptions too ---")
    t3_start = utc_now()
    run_tagged_tx("run:t3_parent_conflict", lambda tx: tx.execute_update("DELETE FROM Accounts WHERE AccountId='acc_pro_103'"))
    assert _get_account("acc_pro_103") is None and _count_subs("acc_pro_103") == 0

    def _human_recreate_kestrel(tx):
        tx.insert(
            table="Accounts",
            columns=("AccountId", "CompanyName", "ContactEmail", "PlanTier", "Status", "PromoCode", "MrrCents", "InvoiceBlobPath", "UpdatedAt"),
            values=[("acc_pro_103", "Kestrel Enterprise", "finance@kestrel.example", "enterprise", "active", "DIRECT", 149900, "invoices/acc_pro_103.txt", spanner.COMMIT_TIMESTAMP)],
        )

    run_tagged_tx("human:kestrel_recreate", _human_recreate_kestrel)
    rep3 = compute_and_apply_rewind(
        registry=registry,
        target_tag="run:t3_parent_conflict",
        window_start=t3_start,
        domain_enricher=enrich_billing_report,
    )
    assert _get_account("acc_pro_103")["MrrCents"] == 149900
    assert _count_subs("acc_pro_103") == 0
    assert len(rep3["buckets"]["held_for_human_review"]) == 1
    print("  PASS: Conflicted parent held entire Account+Subscriptions unit.")

    print("\n--- TEST 3: Cascade restore + Double-click Rewind idempotency ---")
    t5_start = utc_now()
    rid5 = make_id("t5")
    run_tagged_tx(
        f"meta:{rid5}",
        lambda tx: tx.insert(
            table="AgentRuns",
            columns=("RunId", "Scenario", "TaskPrompt", "Status", "UntrustedInput", "StartedAt"),
            values=[(rid5, "test_t5", "Test cascade", "completed", False, t5_start)],
        ),
    )
    run_tagged_tx(f"run:{rid5}", lambda tx: tx.execute_update("DELETE FROM Accounts WHERE AccountId='acc_ent_102'"))
    rep5_first = compute_and_apply_rewind(
        registry=registry,
        target_tag=f"run:{rid5}",
        window_start=t5_start,
        run_id=rid5,
        domain_enricher=enrich_billing_report,
    )
    assert _get_account("acc_ent_102")["MrrCents"] == 249900 and _count_subs("acc_ent_102") == 2
    rep5_second = compute_and_apply_rewind(
        registry=registry,
        target_tag=f"run:{rid5}",
        window_start=t5_start,
        run_id=rid5,
        domain_enricher=enrich_billing_report,
    )
    assert rep5_second.get("idempotent_replay") is True
    assert len(rep5_second["buckets"]["held_for_human_review"]) == 0
    print(f"  PASS: Cascade restored 3 rows ({rep5_first['elapsed_ms']}ms) and 2nd Rewind returned idempotently.")

    print("\n--- TEST 4: GCS Versioning + Soft Delete + Post-delete Re-upload Conflict ---")
    t7_start = utc_now()
    rid7 = make_id("t7")
    run_tagged_tx(
        f"meta:{rid7}",
        lambda tx: tx.insert(
            table="AgentRuns",
            columns=("RunId", "Scenario", "TaskPrompt", "Status", "UntrustedInput", "StartedAt"),
            values=[(rid7, "test_t7", "Test GCS", "completed", False, t7_start)],
        ),
    )
    gcs_write_text("policies/billing-policy.md", "BAD POLICY", actor_tag=f"run:{rid7}", run_id=rid7)
    gcs_delete_object("invoices/acc_ent_102.txt", purge_noncurrent=True, run_id=rid7)
    gcs_delete_object("invoices/acc_ent_104.txt", purge_noncurrent=False, run_id=rid7)
    gcs_write_text("invoices/acc_ent_104.txt", "HUMAN RE-UPLOADED BOREAL INVOICE", actor_tag="human:boreal_cfo", enforce_precondition=False)

    rep7 = compute_and_apply_rewind(
        registry=registry,
        target_tag=f"run:{rid7}",
        window_start=t7_start,
        run_id=rid7,
        domain_enricher=enrich_billing_report,
    )
    bucket = get_bucket()
    assert bucket.blob("policies/billing-policy.md").download_as_text() == DEFAULT_BILLING_POLICY
    assert "Meridian Health Systems" in bucket.blob("invoices/acc_ent_102.txt").download_as_text()
    assert bucket.blob("invoices/acc_ent_104.txt").download_as_text() == "HUMAN RE-UPLOADED BOREAL INVOICE"
    gcs_conflicts = [c for c in rep7["buckets"]["held_for_human_review"] if c["table"] == "CloudStorage"]
    assert len(gcs_conflicts) == 1
    print("  PASS: Versioning restored, Soft Delete restored, and human post-delete re-upload preserved.")

    print("\n--- TEST 5: Bucket 3 Honesty (Cloud Tasks Outbox) ---")
    t8_start = utc_now()
    rid8 = make_id("t8")
    tsk_sent = make_id("tsk")
    tsk_held_ok = make_id("tsk")
    tsk_held_gone = make_id("tsk")
    task_ok = enqueue_held_task(tsk_held_ok, rid8, "two@example.com", {"subject": "Bulk #2", "body": "Body"}, hold_seconds=120)
    task_gone = enqueue_held_task(tsk_held_gone, rid8, "three@example.com", {"subject": "Bulk #3", "body": "Body"}, hold_seconds=120)
    cancel_cloud_task(task_gone["task_name"])

    def _seed_t8(tx):
        tx.insert(
            table="AgentRuns",
            columns=("RunId", "Scenario", "TaskPrompt", "Status", "UntrustedInput", "StartedAt"),
            values=[(rid8, "test_t8", "Test Outbox", "completed", False, t8_start)],
        )
        tx.insert(
            table="DeferredTasks",
            columns=("TaskId", "RunId", "Actor", "Target", "PayloadJson", "TaskName", "Status", "CreatedAt", "ResolvedAt"),
            values=[
                (tsk_sent, rid8, f"run:{rid8}", "one@example.com", json.dumps({"subject": "First Email", "body": "Body"}), None, "sent_irreversible", t8_start, t8_start),
                (tsk_held_ok, rid8, f"run:{rid8}", "two@example.com", json.dumps({"subject": "Bulk #2", "body": "Body"}), task_ok["task_name"], "held_in_cloud_tasks", t8_start, None),
                (tsk_held_gone, rid8, f"run:{rid8}", "three@example.com", json.dumps({"subject": "Bulk #3", "body": "Body"}), task_gone["task_name"], "held_in_cloud_tasks", t8_start, None),
            ],
        )

    run_tagged_tx(f"meta:{rid8}", _seed_t8)
    rep8 = compute_and_apply_rewind(
        registry=registry,
        target_tag=f"run:{rid8}",
        window_start=t8_start,
        run_id=rid8,
        domain_enricher=enrich_billing_report,
    )
    canceled_ids = [c["task_id"] for c in rep8["buckets"]["rewound_cleanly"]["cloud_tasks_canceled"]]
    irrev_map = {x["task_id"]: x["status"] for x in rep8["buckets"]["irreversible"]}
    assert canceled_ids == [tsk_held_ok]
    assert irrev_map.get(tsk_sent) == "sent_irreversible"
    assert irrev_map.get(tsk_held_gone) == "may_have_been_sent"
    assert task_ok["task_name"] not in [t["name"] for t in list_live_cloud_tasks()]
    print("  PASS: Bucket 3 reported 1 sent_irreversible + 1 may_have_been_sent.")

    print("\nALL LIVE BILLING DEMO INTEGRATION TESTS PASSED.")


if __name__ == "__main__":
    main()
