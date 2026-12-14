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

"""Real concurrent customer traffic generator (signups and seat upgrades against live Spanner & GCS)."""

from __future__ import annotations

import json
import random
import threading
import time
from typing import Any

from google.cloud import spanner

from command_z.connectors.gcs import gcs_write_text
from command_z.spanner_store import get_database, make_id, run_tagged_tx, utc_now

__all__ = [
    "LiveTrafficLoop",
    "add_real_customer_signup",
    "add_real_seat_upgrade",
    "live_traffic",
]

_SIGNUP_NAMES = [
    ("Solaris Cloud", "billing@solariscloud.example", "pro", 89900, 25),
    ("Harborline Bio", "ap@harborline.example", "enterprise", 195000, 40),
    ("Verve Analytics", "finance@verve.example", "pro", 49900, 12),
    ("Cedarstone Freight", "ops@cedarstone.example", "pro", 69900, 18),
    ("Lumen Grid", "billing@lumengrid.example", "enterprise", 219900, 50),
    ("Peakform Audio", "team@peakform.example", "pro", 34900, 9),
]


def add_real_customer_signup(idx: int | None = None) -> dict[str, Any]:
    """Create a real concurrent human customer signup (Spanner + GCS + instant welcome email)."""
    name, email, tier, mrr, seats = _SIGNUP_NAMES[
        (idx if idx is not None else random.randint(0, 99)) % len(_SIGNUP_NAMES)
    ]
    new_id = f"acc_live_{make_id('c')[-4:]}"
    sub_id = f"sub_{new_id[-4:]}_core"
    blob_path = f"invoices/{new_id}.txt"
    tag = f"human:signup_{new_id[-4:]}"

    def _signup_tx(tx):
        tx.insert(
            table="Accounts",
            columns=(
                "AccountId",
                "CompanyName",
                "ContactEmail",
                "PlanTier",
                "Status",
                "PromoCode",
                "MrrCents",
                "InvoiceBlobPath",
                "UpdatedAt",
            ),
            values=[
                (
                    new_id,
                    name,
                    email,
                    tier,
                    "active",
                    "LIVE_SIGNUP",
                    mrr,
                    blob_path,
                    spanner.COMMIT_TIMESTAMP,
                )
            ],
        )
        tx.insert(
            table="Subscriptions",
            columns=("AccountId", "SubscriptionId", "ProductName", "Seats", "MonthlyPriceCents", "Status"),
            values=[(new_id, sub_id, f"{tier.title()} Platform", seats, mrr, "active")],
        )

    run_tagged_tx(tag, _signup_tx)
    gcs_write_text(
        blob_path,
        f"INVOICE RECORD - {name}\nAccountId: {new_id}\nPlanTier: {tier}\nMRR: ${mrr / 100:,.2f}\n",
        actor_tag=tag,
        enforce_precondition=False,
    )

    task_id = make_id("tsk")
    now = utc_now()

    def _log_welcome(tx):
        tx.insert(
            table="DeferredTasks",
            columns=("TaskId", "RunId", "Actor", "Target", "PayloadJson", "TaskName", "Status", "CreatedAt", "ResolvedAt"),
            values=[
                (
                    task_id,
                    None,
                    tag,
                    email,
                    json.dumps(
                        {
                            "subject": f"Welcome to CloudGoods, {name}!",
                            "body": f"Your {tier} plan ({seats} seats) is now live.",
                        }
                    ),
                    None,
                    "sent_irreversible",
                    now,
                    now,
                )
            ],
        )

    run_tagged_tx(tag, _log_welcome)
    return {
        "kind": "signup",
        "actor": tag,
        "account_id": new_id,
        "company_name": name,
        "mrr_cents": mrr,
        "timestamp": now.isoformat(),
        "summary": f"Customer {name} signed up (+${mrr // 100:,}/mo)",
    }


def add_real_seat_upgrade() -> dict[str, Any] | None:
    """Real concurrent human customer upgrades seats on an active paying subscription."""
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT a.AccountId, a.CompanyName, s.SubscriptionId, s.Seats, a.MrrCents "
                "FROM Accounts a JOIN Subscriptions s ON a.AccountId = s.AccountId "
                "WHERE a.Status = 'active' AND a.MrrCents > 0 ORDER BY a.AccountId"
            )
        )
    if not rows:
        return None
    acc_id, company, sub_id, seats, mrr = random.choice(rows)
    new_seats = int(seats) + 2
    new_mrr = int(mrr) + 5000
    tag = f"human:upgrade_{acc_id[-3:]}"

    def _upgrade_tx(tx):
        tx.execute_update(
            "UPDATE Subscriptions SET Seats = @seats WHERE AccountId = @aid AND SubscriptionId = @sid",
            params={"seats": new_seats, "aid": acc_id, "sid": sub_id},
            param_types={
                "seats": spanner.param_types.INT64,
                "aid": spanner.param_types.STRING,
                "sid": spanner.param_types.STRING,
            },
        )
        tx.execute_update(
            "UPDATE Accounts SET MrrCents = @mrr, UpdatedAt = PENDING_COMMIT_TIMESTAMP() WHERE AccountId = @aid",
            params={"mrr": new_mrr, "aid": acc_id},
            param_types={
                "mrr": spanner.param_types.INT64,
                "aid": spanner.param_types.STRING,
            },
        )

    run_tagged_tx(tag, _upgrade_tx)
    return {
        "kind": "seat_upgrade",
        "actor": tag,
        "account_id": acc_id,
        "company_name": company,
        "seats": new_seats,
        "timestamp": utc_now().isoformat(),
        "summary": f"{company} upgraded {sub_id} -> {new_seats} seats (+$50/mo)",
    }


class LiveTrafficLoop:
    """Background thread emitting real Spanner + GCS customer writes while the demo runs."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._counter = 0
        self.recent_events: list[dict[str, Any]] = []

    @property
    def enabled(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        with self._lock:
            if self.enabled:
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="live-traffic")
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()

    def clear_log(self) -> None:
        with self._lock:
            self.recent_events.clear()
            self._counter = 0

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if self._counter % 2 == 0:
                    ev = add_real_customer_signup(idx=self._counter // 2)
                else:
                    ev = add_real_seat_upgrade() or add_real_customer_signup(idx=self._counter)
                self._counter += 1
                with self._lock:
                    self.recent_events.insert(0, ev)
                    del self.recent_events[15:]
            except Exception as exc:
                with self._lock:
                    self.recent_events.insert(0, {"kind": "error", "summary": str(exc)})
            for _ in range(35):
                if self._stop.is_set():
                    break
                time.sleep(0.1)


live_traffic = LiveTrafficLoop()
