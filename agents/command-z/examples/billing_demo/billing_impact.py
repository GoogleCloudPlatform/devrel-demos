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

"""Billing domain enricher for the generic Command-Z Incident Remediation Report.

Attaches SaaS billing metrics (paying MRR at risk/restored/held, external refund
totals, per-account summaries, and structured bucket keys expected by the demo UI)
via the core `domain_enricher` callback without hardcoding billing math in `command_z`.
"""

from __future__ import annotations

from typing import Any

from command_z.connector import ConnectorRewindOutcome, RewindCapability

__all__ = ["enrich_billing_report"]


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _fmt_dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _extract_account_mrr_cents(row: dict[str, Any]) -> int:
    vals = row.get("restored_values") or row.get("old_values") or row.get("pre_run_values") or {}
    return _safe_int(vals.get("MrrCents"), 0)


def _summarize_spanner_accounts(
    spanner_rows: list[dict[str, Any]],
    account_context: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    ctx_map = account_context or {}
    grouped: dict[str, dict[str, Any]] = {}
    for row in spanner_rows:
        keys = row.get("keys") or {}
        acc_id = str(keys.get("AccountId") or "unknown")
        ctx_acc = ctx_map.get(acc_id) or {}
        entry = grouped.setdefault(
            acc_id,
            {
                "item_id": f"spanner:account:{acc_id}",
                "account_id": acc_id,
                "company_name": str(ctx_acc.get("CompanyName") or acc_id),
                "plan_tier": str(ctx_acc.get("PlanTier") or ""),
                "mrr_cents": _safe_int(ctx_acc.get("MrrCents"), 0),
                "account_op": None,
                "agent_did": None,
                "subscriptions_count": 0,
                "subscription_ids": [],
            },
        )
        vals = row.get("restored_values") or row.get("old_values") or {}
        if row.get("table") == "Accounts":
            if vals.get("CompanyName"):
                entry["company_name"] = str(vals["CompanyName"])
            if vals.get("PlanTier"):
                entry["plan_tier"] = str(vals["PlanTier"])
            if "MrrCents" in vals and vals["MrrCents"] is not None:
                entry["mrr_cents"] = _safe_int(vals["MrrCents"], entry["mrr_cents"])
            entry["account_op"] = row.get("rewind_applied") or row.get("op")
            entry["agent_did"] = row.get("agent_did") or row.get("agent_mod")
        elif row.get("table") == "Subscriptions":
            entry["subscriptions_count"] += 1
            sid = str(keys.get("SubscriptionId") or "")
            if sid:
                entry["subscription_ids"].append(sid)

    return sorted(grouped.values(), key=lambda x: (-x["mrr_cents"], x["account_id"]))


def enrich_billing_report(
    report: dict[str, Any],
    connector_outcomes: list[ConnectorRewindOutcome],
) -> dict[str, Any]:
    """Attach billing MRR impact, account summaries, and UI bucket views to a core report."""
    db_rewound: list[dict[str, Any]] = []
    gcs_results: list[dict[str, Any]] = []
    tasks_canceled: list[dict[str, Any]] = []
    compensating_actions: list[dict[str, Any]] = []
    account_context: dict[str, dict[str, Any]] = {}

    for outcome in connector_outcomes:
        meta = outcome.metadata or {}
        if outcome.connector_id in ("spanner", "cloud_spanner"):
            db_rewound.extend(outcome.rewound_items)
            if isinstance(meta.get("account_context"), dict):
                account_context.update(meta["account_context"])
        elif outcome.connector_id == "cloud_storage":
            gcs_results.extend(meta.get("gcs_results", outcome.rewound_items))
        elif outcome.connector_id == "cloud_tasks_outbox":
            tasks_canceled.extend(outcome.rewound_items)
        elif outcome.capability == RewindCapability.COMPENSATING_ACTION:
            compensating_actions.extend(outcome.rewound_items)

    clean_gcs = [g for g in gcs_results if g.get("status") in ("rewound", "would_restore")]
    account_summaries = _summarize_spanner_accounts(db_rewound, account_context=account_context)

    conflicts = (report.get("buckets") or {}).get("held_for_human_review") or []
    irreversible = (report.get("buckets") or {}).get("irreversible") or []
    dry_run = bool(report.get("dry_run"))
    elapsed_ms = int(report.get("elapsed_ms") or 0)

    mrr_auto_cents = sum(a["mrr_cents"] for a in account_summaries)
    mrr_held_cents = 0
    for c in conflicts:
        if c.get("table") == "AccountUnit":
            val = _extract_account_mrr_cents(c)
            uid = c.get("unit_id") or c.get("account_id")
            if val == 0 and uid in account_context:
                val = _safe_int(account_context[uid].get("MrrCents"), 0)
            mrr_held_cents += val
            if uid and "account_id" not in c:
                c["account_id"] = uid
    total_mrr_at_risk_cents = mrr_auto_cents + mrr_held_cents
    external_saas_items = [x for x in irreversible if x.get("kind") == "external_saas"]
    external_refunds_settled_cents = sum(_safe_int(x.get("amount_cents"), 0) for x in external_saas_items)

    imp = dict(report.get("impact") or {})
    imp.update(
        {
            "total_mrr_at_risk_cents": total_mrr_at_risk_cents,
            "mrr_auto_restored_cents": mrr_auto_cents,
            "mrr_held_for_human_cents": mrr_held_cents,
            "external_refunds_settled_cents": external_refunds_settled_cents,
            "external_saas_actions_count": len(external_saas_items),
            "spanner_rows_affected": len(db_rewound),
            "accounts_auto_restored": len(account_summaries),
            "gcs_files_affected": len(clean_gcs),
            "cloud_tasks_stopped": len(tasks_canceled),
            "compensating_actions_count": len(compensating_actions),
        }
    )
    report["impact"] = imp
    report["account_summaries"] = account_summaries

    rw_bucket = dict((report.get("buckets") or {}).get("rewound_cleanly") or {})
    rw_bucket.update(
        {
            "spanner_rows": db_rewound,
            "gcs_files": clean_gcs,
            "cloud_tasks_canceled": tasks_canceled,
            "compensating_actions": compensating_actions,
        }
    )
    report["buckets"]["rewound_cleanly"] = rw_bucket

    action_verb = "Mapped ready-to-unwind" if dry_run else "Rewound"
    ext_note = (
        f" (incl. {_fmt_dollars(external_refunds_settled_cents)} settled externally in Stripe)"
        if external_refunds_settled_cents > 0
        else ""
    )
    comp_note = (
        f", and {'planned' if dry_run else 'applied'} {len(compensating_actions)} compensating action(s)"
        if compensating_actions
        else ""
    )
    report["summary"] = (
        f"{action_verb} {len(db_rewound)} Spanner row(s) ({_fmt_dollars(mrr_auto_cents)}/mo MRR), "
        f"{len(clean_gcs)} Cloud Storage file(s), and "
        f"{'identified' if dry_run else 'canceled'} {len(tasks_canceled)} held Cloud Task(s){comp_note} "
        f"in {elapsed_ms}ms. "
        f"{len(conflicts)} conflict(s) held for human review ({_fmt_dollars(mrr_held_cents)}/mo MRR); "
        f"{len(irreversible)} external action(s) already irreversible{ext_note}."
    )

    report["custom_impact_rows"] = [
        ("Paying MRR At Risk", f"{_fmt_dollars(total_mrr_at_risk_cents)}/mo"),
        (
            f"Paying MRR {'Ready to Restore' if dry_run else 'Restored Automatically'}",
            f"{_fmt_dollars(mrr_auto_cents)}/mo",
        ),
        ("Paying MRR Held for Human Review", f"{_fmt_dollars(mrr_held_cents)}/mo"),
        (
            "External SaaS Refunds Settled (Irreversible)",
            f"{_fmt_dollars(external_refunds_settled_cents)} ({len(external_saas_items)} tx)",
        ),
    ]
    report["memory_rollback_parity"] = {
        "vertex_api": "RollbackMemory",
        "wired_in_demo": False,
        "scope": (
            "Memory Bank's RollbackMemory API reverts internal agent memory revisions (not wired in this repo); "
            "Command-Z complements it by mapping and unwinding external tool side effects across "
            "databases, object storage, deferred outboxes, and external APIs."
        ),
    }
    report["custom_sections"] = [
        (
            "Complementary Memory Rollback (Not Wired in Repo)",
            [
                "- **Companion API:** `RollbackMemory`",
                f"- **Complementary Scope:** {report['memory_rollback_parity']['scope']}",
            ],
        )
    ]
    return report
