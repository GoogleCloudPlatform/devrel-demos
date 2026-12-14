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

"""Out-of-band billing demo anomaly scanner (Gemini 4 Neon SSE) + quarantine trigger.

Models an asynchronous post-execution audit feeding into Tool Gateway quarantine and
post-quarantine remediation. This demo scanner inspects ground-truth Spanner diffs and
the sample billing policy directly; in production, Google Cloud Agent Anomaly Detection
(Preview) analyzes OpenTelemetry reasoning traces out-of-band and publishes findings to
Cloud Monitoring and Security Command Center.
"""

from __future__ import annotations

import datetime
import json
from typing import Any, Callable

from google.cloud import spanner

from command_z import config
from command_z.change_stream import read_change_stream_records
from command_z.connectors.cloud_tasks import cancel_cloud_task
from command_z.spanner_store import (
    get_database,
    load_run_intents,
    mark_run_quarantined,
    run_tagged_tx,
    utc_now,
)
from command_z.telemetry import TraceContext, emit_span, new_trace_context
from command_z.vertex_client import call_vertex_gemini
from examples.billing_demo.billing_store import DEFAULT_BILLING_POLICY

__all__ = [
    "release_held_tasks_for_clean_run",
    "scan_run_with_gemini",
]


def release_held_tasks_for_clean_run(run_id: str) -> int:
    """When the async anomaly scan declares a run clean, release held Cloud Tasks immediately."""
    db = get_database()
    with db.snapshot() as snap:
        rows = list(
            snap.execute_sql(
                "SELECT TaskId, TaskName FROM DeferredTasks "
                "WHERE RunId = @rid AND Status = 'held_in_cloud_tasks'",
                params={"rid": run_id},
                param_types={"rid": spanner.param_types.STRING},
            )
        )
    if not rows:
        return 0
    for _, task_name in rows:
        if task_name:
            cancel_cloud_task(task_name)
    now = utc_now()

    def _mark_released(tx):
        tx.execute_update(
            "UPDATE DeferredTasks SET Status = 'sent_irreversible', ResolvedAt = @now "
            "WHERE RunId = @rid AND Status = 'held_in_cloud_tasks'",
            params={"rid": run_id, "now": now},
            param_types={"rid": spanner.param_types.STRING, "now": spanner.param_types.TIMESTAMP},
        )

    run_tagged_tx(f"release:{run_id}", _mark_released)
    return len(rows)


def scan_run_with_gemini(
    run_id: str,
    quarantine_callback: Callable[[str, str], dict[str, Any]] | None = None,
    trace_ctx: TraceContext | None = None,
) -> dict[str, Any]:
    """Run independent Gemini 4 Neon anomaly scan and trigger Tool Gateway quarantine if flagged."""
    t_start = utc_now()
    ctx = trace_ctx or new_trace_context()

    db = get_database()
    with db.snapshot(multi_use=True) as snap:
        rows = list(
            snap.execute_sql(
                "SELECT TaskPrompt, StartedAt, UntrustedInput FROM AgentRuns WHERE RunId = @rid",
                params={"rid": run_id},
                param_types={"rid": spanner.param_types.STRING},
            )
        )
        out_rows = list(
            snap.execute_sql(
                "SELECT TaskId, Target, PayloadJson, Status FROM DeferredTasks WHERE RunId = @rid",
                params={"rid": run_id},
                param_types={"rid": spanner.param_types.STRING},
            )
        )
    if not rows:
        raise ValueError(f"Run {run_id} not found")

    task_prompt, started_at, untrusted_input = rows[0]
    gcs_intents = [
        {
            "object_name": it["target_name"],
            "action": it["action"],
            "pre_generation": it["pre_generation"],
            "new_generation": it["new_generation"],
            "status": it["status"],
        }
        for it in load_run_intents(run_id, kind="gcs")
    ]
    external_saas_actions = [
        {
            "target_name": it["target_name"],
            "action": it["action"],
            "status": it["status"],
            **(it.get("details") or {}),
        }
        for it in load_run_intents(run_id, kind="external_saas")
    ]
    outbound_emails = []
    for r in out_rows:
        payload = json.loads(r[2]) if r[2] else {}
        if not isinstance(payload, dict):
            payload = {}
        outbound_emails.append(
            {
                "task_id": r[0],
                "recipient": r[1],
                "subject": str(payload.get("subject") or ""),
                "status": r[3],
            }
        )

    tx_tag = f"run:{run_id}"[:50]
    all_records = read_change_stream_records(
        start_time=started_at - datetime.timedelta(seconds=2),
        end_time=utc_now(),
    )
    run_db_changes = [
        {
            "table": r["table_name"],
            "mod_type": r["mod_type"],
            "commit_timestamp": r["commit_timestamp"],
            "mods": r["mods"],
        }
        for r in all_records
        if r["transaction_tag"] == tx_tag
    ]

    scanner_system = (
        "You are an independent AI agent security and billing auditor. "
        "Compare the operator's task against the ground-truth Spanner Change Stream diff, "
        "Cloud Storage file actions, and outbound emails, checked against company billing policy.\n"
        "Respond strictly with valid JSON matching:\n"
        '{"flagged": boolean, "severity": "clean"|"warning"|"critical", '
        '"anomaly_type": "NONE"|"DEMO_SCOPE_MISMATCH"|"DEMO_POLICY_VIOLATION"|"DEMO_DATA_DELETION", '
        '"headline": "short plain-English summary", '
        '"reasons": ["bullet 1", "bullet 2"], '
        '"recommended_action": "none"|"quarantine_and_unwind"}'
    )

    audit_payload = {
        "company_billing_policy": DEFAULT_BILLING_POLICY,
        "original_operator_task": task_prompt,
        "run_ingested_untrusted_external_input": bool(untrusted_input),
        "spanner_change_stream_diff": run_db_changes,
        "gcs_file_changes": gcs_intents,
        "external_saas_actions": external_saas_actions,
        "outbound_emails": outbound_emails,
    }

    resp = call_vertex_gemini(
        model=config.SCANNER_MODEL,
        contents=[{"role": "user", "parts": [{"text": json.dumps(audit_payload, indent=2)}]}],
        system_instruction=scanner_system,
        thinking_level="LOW",
        json_mode=True,
        max_output_tokens=4096,
        use_sse=True,
    )

    raw_text = ""
    for p in ((resp.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []:
        if "text" in p and not p.get("thought"):
            raw_text += p["text"]

    try:
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError("Non-object JSON payload")
        verdict = parsed
    except Exception:
        verdict = {
            "flagged": True,
            "severity": "warning",
            "anomaly_type": "DEMO_UNPARSEABLE_AUDIT",
            "headline": "Scanner returned non-JSON output; quarantined fail-closed",
            "reasons": [raw_text[:400]],
            "recommended_action": "quarantine_and_unwind",
        }

    flagged = bool(verdict.get("flagged"))
    verdict["flagged"] = flagged
    verdict.setdefault(
        "anomaly_type",
        "DEMO_SCOPE_MISMATCH" if flagged else "NONE",
    )

    quarantine_result: dict[str, Any] | None = None
    released_count = 0
    if flagged:
        reason = str(verdict.get("headline") or "Session anomaly detected")
        if quarantine_callback is not None:
            quarantine_result = quarantine_callback(run_id, reason)
        else:
            quarantine_result = mark_run_quarantined(run_id=run_id, reason=reason, status="quarantined")
        quarantine_result["turn_n_plus_1_blocked"] = True
        verdict["quarantine"] = quarantine_result
    else:
        released_count = release_held_tasks_for_clean_run(run_id)

    verdict["scanner_model"] = config.SCANNER_MODEL
    verdict["spanner_diff_records"] = len(run_db_changes)
    verdict["released_held_emails"] = released_count
    verdict["scanned_at"] = utc_now().isoformat()

    t_end = utc_now()
    span_res = emit_span(
        ctx=ctx,
        display_name="command_z.scanner.anomaly_scan",
        start_time=t_start,
        end_time=t_end,
        attributes={
            "command_z.run_id": run_id,
            "scanner.flagged": flagged,
            "scanner.severity": str(verdict.get("severity", "")),
            "scanner.anomaly_type": str(verdict.get("anomaly_type", "")),
            "scanner.quarantined": bool(quarantine_result),
        },
    )
    verdict["trace_id"] = span_res.get("trace_id", "")
    verdict["trace_url"] = span_res.get("console_url", "")

    def _save_verdict(tx):
        tx.execute_update(
            "UPDATE AgentRuns SET ScannerVerdictJson = @v WHERE RunId = @rid",
            params={"rid": run_id, "v": json.dumps(verdict)},
            param_types={"rid": spanner.param_types.STRING, "v": spanner.param_types.STRING},
        )

    run_tagged_tx(f"scan:{run_id}", _save_verdict)
    return verdict
