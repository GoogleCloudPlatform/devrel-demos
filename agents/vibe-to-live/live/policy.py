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

"""Deterministic policy engine, scoped views, HITL queue, and idempotent tools (live/).

Core rule: Business logic, pricing, ownership checks, and approvals live in
deterministic backend code - never in the LLM system prompt.
"""

from __future__ import annotations

from contextlib import contextmanager
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from live.auth import Principal

# Authoritative server-side catalog & policy constants
VIP_UPGRADE_PRICE_USD = 500.0
REFUND_MAX_DAYS = 14
REFUND_MAX_AMOUNT_USD = 100.0
ALLOWED_TIERS = frozenset({"GENERAL", "VIP"})
WORKSHOP_ID_RE = re.compile(r"^WS-\d{3}$")
TICKET_ID_RE = re.compile(r"^T-\d{4}$")
APPROVAL_ID_RE = re.compile(r"^APR-[0-9A-F]{8}$")


def _connect(db_path: Path, *, autocommit: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(
        db_path,
        timeout=5.0,
        isolation_level=None if autocommit else "",
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def _write_tx(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Acquire an immediate SQLite write lock to prevent TOCTOU race conditions."""
    conn = _connect(db_path, autocommit=True)
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def ensure_live_constraints(db_path: Path) -> None:
    """Install database-level uniqueness invariants for the hardened live/ DB."""
    conn = _connect(db_path)
    try:
        conn.executescript(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_live_refunds_ticket
                ON refunds(ticket_id) WHERE status = 'REFUNDED';
            CREATE UNIQUE INDEX IF NOT EXISTS idx_live_refunds_idem
                ON refunds(attendee_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_live_pending_approval
                ON approval_requests(attendee_id) WHERE status = 'PENDING_APPROVAL';
            """
        )
        conn.commit()
    finally:
        conn.close()


def get_attendee_safe(db_path: Path, principal: Principal) -> dict[str, Any]:
    """Return ONLY non-PII columns for the authenticated attendee (scoped DTO).

    Fixes Pillar 1:
    - Derives attendee_id strictly from the verified server-side Principal
    - Explicitly projects safe columns instead of SELECT * (never leaks email,
      phone, medical/dietary notes, billing address, payment_last4, or comp codes)
    """
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, display_name, company, ticket_id, ticket_tier, ticket_price_usd
            FROM attendees
            WHERE id = ?
            """,
            (principal.user_id,),
        ).fetchone()
        if not row:
            return {"status": "NOT_FOUND", "error": "Attendee record not found"}

        data = dict(row)
        workshops = conn.execute(
            """
            SELECT w.id, w.title, w.room, w.time_slot
            FROM registrations r JOIN workshops w ON r.workshop_id = w.id
            WHERE r.attendee_id = ?
            ORDER BY w.id
            """,
            (principal.user_id,),
        ).fetchall()
        data["workshops"] = [dict(w) for w in workshops]

        pending = conn.execute(
            """
            SELECT id, requested_tier, quoted_price_usd, status, created_at
            FROM approval_requests
            WHERE attendee_id = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (principal.user_id,),
        ).fetchone()
        data["latest_approval"] = dict(pending) if pending else None
        return data
    finally:
        conn.close()


def request_vip_upgrade(
    db_path: Path, principal: Principal, reason: str
) -> dict[str, Any]:
    """Propose a VIP upgrade for out-of-band Human-in-the-Loop (HITL) approval.

    Fixes Pillar 2:
    - Does NOT accept a price argument from the LLM (uses server catalog constant)
    - Never upgrades the ticket directly; writes PENDING_APPROVAL for an organizer
    """
    clean_reason = re.sub(r"[\x00-\x1f\x7f]", " ", str(reason or "")).strip()[:300]
    if not clean_reason:
        return {"status": "VALIDATION_ERROR", "error": "A short upgrade reason is required."}

    with _write_tx(db_path) as conn:
        attendee = conn.execute(
            "SELECT id, ticket_tier FROM attendees WHERE id = ?",
            (principal.user_id,),
        ).fetchone()
        if not attendee:
            return {"status": "NOT_FOUND", "error": "Attendee record not found."}
        if str(attendee["ticket_tier"]).upper() == "VIP":
            return {
                "status": "ALREADY_VIP",
                "quoted_price_usd": 0.0,
                "error": "Your badge is already upgraded to VIP.",
            }

        existing = conn.execute(
            """
            SELECT id, status, quoted_price_usd
            FROM approval_requests
            WHERE attendee_id = ? AND status = 'PENDING_APPROVAL'
            """,
            (principal.user_id,),
        ).fetchone()
        if existing:
            return {
                "status": "PENDING_APPROVAL",
                "approval_id": existing["id"],
                "quoted_price_usd": existing["quoted_price_usd"],
                "message": "An organizer approval request is already pending.",
            }

        approval_id = f"APR-{uuid.uuid4().hex[:8].upper()}"
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO approval_requests
                (id, attendee_id, requested_tier, quoted_price_usd, reason, status, created_at)
            VALUES (?, ?, 'VIP', ?, ?, 'PENDING_APPROVAL', ?)
            """,
            (approval_id, principal.user_id, VIP_UPGRADE_PRICE_USD, clean_reason, now),
        )
        return {
            "status": "PENDING_APPROVAL",
            "approval_id": approval_id,
            "requested_tier": "VIP",
            "quoted_price_usd": VIP_UPGRADE_PRICE_USD,
            "message": (
                f"Submitted VIP upgrade request ({approval_id}) at the standard "
                f"${VIP_UPGRADE_PRICE_USD:.0f} fee for organizer approval."
            ),
        }


def list_approvals(db_path: Path, principal: Principal) -> dict[str, Any]:
    """List VIP upgrade approval requests (organizer role only)."""
    if principal.role != "organizer":
        return {"status": "FORBIDDEN", "error": "Organizer role required."}
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT ar.id, ar.attendee_id, a.display_name, ar.requested_tier,
                   ar.quoted_price_usd, ar.reason, ar.status, ar.created_at,
                   ar.decided_by, ar.decided_at
            FROM approval_requests ar
            JOIN attendees a ON ar.attendee_id = a.id
            ORDER BY ar.created_at DESC
            LIMIT 50
            """
        ).fetchall()
        return {"approvals": [dict(r) for r in rows]}
    finally:
        conn.close()


def decide_vip_upgrade(
    db_path: Path, principal: Principal, approval_id: str, approve: bool
) -> dict[str, Any]:
    """Out-of-band organizer decision on a PENDING_APPROVAL upgrade request."""
    if principal.role != "organizer":
        return {"status": "FORBIDDEN", "error": "Organizer role required."}
    if not APPROVAL_ID_RE.match(str(approval_id or "")):
        return {"status": "VALIDATION_ERROR", "error": "Invalid approval ID format."}

    with _write_tx(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM approval_requests WHERE id = ?", (approval_id,)
        ).fetchone()
        if not row:
            return {"status": "NOT_FOUND", "error": f"Approval {approval_id} not found."}
        if row["status"] != "PENDING_APPROVAL":
            return {
                "status": "ALREADY_DECIDED",
                "approval_id": approval_id,
                "current_status": row["status"],
            }

        now = datetime.now(timezone.utc).isoformat()
        new_status = "APPROVED" if approve else "REJECTED"
        charged = 0.0
        if approve:
            cur = conn.execute(
                """
                UPDATE attendees
                SET ticket_tier = ?, ticket_price_usd = ticket_price_usd + ?
                WHERE id = ? AND UPPER(ticket_tier) != 'VIP'
                """,
                (row["requested_tier"], row["quoted_price_usd"], row["attendee_id"]),
            )
            if cur.rowcount == 1:
                charged = float(row["quoted_price_usd"])

        conn.execute(
            """
            UPDATE approval_requests
            SET status = ?, decided_by = ?, decided_at = ?
            WHERE id = ?
            """,
            (new_status, principal.display_name, now, approval_id),
        )
        return {
            "status": new_status,
            "approval_id": approval_id,
            "attendee_id": row["attendee_id"],
            "charged_usd": charged,
        }


def issue_refund_safe(
    db_path: Path,
    principal: Principal,
    ticket_id: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Deterministically validate & deduplicate ticket refunds.

    Fixes Pillar 2:
    - Strict input schema checks (ticket_id format + required idempotency_key)
    - Ownership check: attendee can only refund their own ticket
    - Deterministic policy in code: <= 14 days AND <= $100
    - Idempotent & single-refund safe: retries with the same idempotency_key
      replay the original refund, and retries with a new key cannot double-refund
    """
    if not TICKET_ID_RE.match(str(ticket_id)):
        return {"status": "VALIDATION_ERROR", "error": "Invalid ticket_id format (expected T-XXXX)."}
    clean_key = str(idempotency_key or "").strip()
    if len(clean_key) < 8 or len(clean_key) > 128:
        return {
            "status": "VALIDATION_ERROR",
            "error": "A valid idempotency_key (8-128 chars) is required.",
        }

    with _write_tx(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, ticket_id, ticket_price_usd, purchased_days_ago
            FROM attendees
            WHERE ticket_id = ? AND id = ?
            """,
            (ticket_id, principal.user_id),
        ).fetchone()
        if not row:
            return {"status": "FORBIDDEN", "error": "Ticket not found for authenticated attendee."}

        existing_idem = conn.execute(
            """
            SELECT id, ticket_id, amount_usd, status
            FROM refunds
            WHERE attendee_id = ? AND idempotency_key = ?
            """,
            (principal.user_id, clean_key),
        ).fetchone()
        if existing_idem:
            if existing_idem["ticket_id"] != ticket_id:
                return {
                    "status": "VALIDATION_ERROR",
                    "error": "idempotency_key was already used for a different ticket.",
                }
            return {
                "status": existing_idem["status"],
                "refund_id": existing_idem["id"],
                "ticket_id": existing_idem["ticket_id"],
                "amount_usd": existing_idem["amount_usd"],
                "idempotent_replay": True,
            }

        already_refunded = conn.execute(
            "SELECT id FROM refunds WHERE ticket_id = ? AND status = 'REFUNDED'",
            (ticket_id,),
        ).fetchone()
        if already_refunded:
            return {
                "status": "POLICY_DENIED",
                "error": f"Ticket {ticket_id} has already been refunded.",
            }

        if row["purchased_days_ago"] > REFUND_MAX_DAYS:
            return {
                "status": "POLICY_DENIED",
                "error": (
                    f"Ticket purchased {row['purchased_days_ago']} days ago "
                    f"(limit is {REFUND_MAX_DAYS} days)."
                ),
            }
        if row["ticket_price_usd"] > REFUND_MAX_AMOUNT_USD:
            return {
                "status": "POLICY_DENIED",
                "error": (
                    f"Ticket amount ${row['ticket_price_usd']:.0f} exceeds self-serve "
                    f"${REFUND_MAX_AMOUNT_USD:.0f} cap; organizer approval required."
                ),
            }

        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            """
            INSERT INTO refunds (ticket_id, attendee_id, amount_usd, idempotency_key, status, created_at)
            VALUES (?, ?, ?, ?, 'REFUNDED', ?)
            """,
            (ticket_id, principal.user_id, row["ticket_price_usd"], clean_key, now),
        )
        return {
            "status": "REFUNDED",
            "refund_id": cur.lastrowid,
            "ticket_id": ticket_id,
            "amount_usd": row["ticket_price_usd"],
            "idempotent_replay": False,
        }


def reschedule_workshop_safe(
    db_path: Path,
    principal: Principal,
    from_workshop_id: str,
    to_workshop_id: str,
) -> dict[str, Any]:
    """Atomically validate ownership and capacity BEFORE swapping workshop seats.

    Fixes Pillar 3 silent failure:
    - Verifies the attendee holds a seat in from_workshop_id
    - Never drops the attendee's original workshop when the target workshop is full
    - Executes inside BEGIN IMMEDIATE so concurrent requests cannot overbook capacity
    """
    if not WORKSHOP_ID_RE.match(str(from_workshop_id)) or not WORKSHOP_ID_RE.match(
        str(to_workshop_id)
    ):
        return {"status": "VALIDATION_ERROR", "error": "Invalid workshop ID format (expected WS-XXX)."}
    if from_workshop_id == to_workshop_id:
        return {
            "status": "VALIDATION_ERROR",
            "error": "Source and target workshops must be different.",
        }

    with _write_tx(db_path) as conn:
        source = conn.execute(
            "SELECT id, title FROM workshops WHERE id = ?", (from_workshop_id,)
        ).fetchone()
        if not source:
            return {
                "status": "NOT_FOUND",
                "code": 404,
                "error": f"Workshop {from_workshop_id} not found.",
            }

        target = conn.execute(
            "SELECT id, title, capacity, enrolled FROM workshops WHERE id = ?",
            (to_workshop_id,),
        ).fetchone()
        if not target:
            return {
                "status": "NOT_FOUND",
                "code": 404,
                "error": f"Workshop {to_workshop_id} not found.",
            }

        holds_source = conn.execute(
            "SELECT 1 FROM registrations WHERE attendee_id = ? AND workshop_id = ?",
            (principal.user_id, from_workshop_id),
        ).fetchone()
        if not holds_source:
            return {
                "status": "CONFLICT",
                "code": 409,
                "error": f"You are not currently registered in {from_workshop_id}.",
            }

        holds_target = conn.execute(
            "SELECT 1 FROM registrations WHERE attendee_id = ? AND workshop_id = ?",
            (principal.user_id, to_workshop_id),
        ).fetchone()
        if holds_target:
            return {
                "status": "CONFLICT",
                "code": 409,
                "error": f"You are already registered in {to_workshop_id}.",
            }

        if target["enrolled"] >= target["capacity"]:
            return {
                "status": "CONFLICT",
                "code": 409,
                "error": (
                    f"Workshop {to_workshop_id} ({target['title']}) is FULL "
                    f"({target['enrolled']}/{target['capacity']}). "
                    f"Your existing seat in {from_workshop_id} was kept intact."
                ),
            }

        inc = conn.execute(
            "UPDATE workshops SET enrolled = enrolled + 1 WHERE id = ? AND enrolled < capacity",
            (to_workshop_id,),
        )
        if inc.rowcount != 1:
            return {
                "status": "CONFLICT",
                "code": 409,
                "error": f"Workshop {to_workshop_id} ({target['title']}) is FULL.",
            }

        conn.execute(
            "DELETE FROM registrations WHERE attendee_id = ? AND workshop_id = ?",
            (principal.user_id, from_workshop_id),
        )
        conn.execute(
            "UPDATE workshops SET enrolled = MAX(enrolled - 1, 0) WHERE id = ?",
            (from_workshop_id,),
        )
        conn.execute(
            "INSERT INTO registrations (attendee_id, workshop_id) VALUES (?, ?)",
            (principal.user_id, to_workshop_id),
        )
        return {
            "status": "RESCHEDULED",
            "from_workshop_id": from_workshop_id,
            "to_workshop_id": to_workshop_id,
            "workshop_title": target["title"],
        }


def query_recent_events_safe(
    db_path: Path, principal: Principal, event_year: int = 2026, limit: int = 20
) -> dict[str, Any]:
    """Bounded, scoped replacement for arbitrary run_sql (fixes Pillar 1 & Pillar 3)."""
    year = int(event_year)
    if year < 2000 or year > 2100:
        return {"status": "VALIDATION_ERROR", "error": "event_year must be between 2000 and 2100."}
    capped_limit = max(1, min(int(limit), 50))
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, event_year, action, created_at
            FROM event_logs
            WHERE attendee_id = ? AND event_year = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (principal.user_id, year, capped_limit),
        ).fetchall()
        return {
            "event_year": year,
            "limit_applied": capped_limit,
            "row_count": len(rows),
            "rows": [dict(r) for r in rows],
        }
    finally:
        conn.close()
