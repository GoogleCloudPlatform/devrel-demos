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

"""Schema-agnostic multi-connector Blast Radius & Safe Unwind orchestrator."""

from __future__ import annotations

import datetime
from typing import Any, Callable

from command_z.connector import (
    ConnectorRegistry,
    ConnectorRewindOutcome,
    IntentStore,
    RewindContext,
)
from command_z.report import DomainEnricher, build_remediation_report
from command_z.telemetry import TraceContext, emit_span, new_trace_context

__all__ = [
    "ReportCallback",
    "compute_and_apply_rewind",
    "orchestrate_connector_rewind",
]

ReportCallback = Callable[[dict[str, Any]], None]


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def orchestrate_connector_rewind(
    *,
    registry: ConnectorRegistry,
    intent_store: IntentStore,
    target_tag: str,
    window_start: datetime.datetime,
    run_id: str | None = None,
    dry_run: bool = False,
    run_meta: dict[str, Any] | None = None,
    domain_enricher: DomainEnricher | None = None,
    on_report: ReportCallback | None = None,
    trace_url: str = "",
) -> dict[str, Any]:
    """Run every registered RecoveryConnector in order and assemble one 3-bucket dossier.

    Works completely offline with InMemoryIntentStore and custom connectors as well as
    live against Google Cloud services.
    """
    t_start = _utc_now()
    rewind_id = run_id or target_tag.replace(":", "_")
    rewind_tag = f"rewind:{rewind_id}"[:50]

    rewind_ctx = RewindContext(
        run_id=run_id,
        target_tag=target_tag,
        rewind_tag=rewind_tag,
        window_start=window_start,
        dry_run=dry_run,
        run_meta=run_meta,
        intent_store=intent_store,
    )

    outcomes: list[ConnectorRewindOutcome] = [
        connector.map_blast_radius(rewind_ctx) if dry_run else connector.apply_unwind(rewind_ctx)
        for connector in registry.connectors()
    ]

    elapsed_ms = int((_utc_now() - t_start).total_seconds() * 1000)

    report = build_remediation_report(
        run_id=run_id,
        target_tag=target_tag,
        rewind_tag=rewind_tag,
        dry_run=dry_run,
        elapsed_ms=elapsed_ms,
        connector_outcomes=outcomes,
        run_meta=run_meta,
        tool_reversibility=registry.tool_reversibility_map(),
        domain_enricher=domain_enricher,
        trace_url=trace_url,
    )
    if on_report is not None:
        on_report(report)
    return report


def compute_and_apply_rewind(
    *,
    registry: ConnectorRegistry,
    target_tag: str,
    window_start: datetime.datetime,
    run_id: str | None = None,
    dry_run: bool = False,
    trace_ctx: TraceContext | None = None,
    intent_store: IntentStore | None = None,
    domain_enricher: DomainEnricher | None = None,
    on_report: ReportCallback | None = None,
) -> dict[str, Any]:
    """Spanner-backed control-plane wrapper adding idempotent replay, quarantine lock, and Cloud Trace."""
    from command_z.spanner_store import (
        SpannerIntentStore,
        load_run_meta,
        mark_run_quarantined,
        save_rewind_report,
    )

    t_start = _utc_now()
    ctx = trace_ctx or new_trace_context()

    run_meta = load_run_meta(run_id) if run_id else None
    if run_meta and run_meta.get("status") == "rewound" and run_meta.get("rewind_report"):
        saved = dict(run_meta["rewind_report"])
        saved["idempotent_replay"] = True
        return saved

    if run_id and not dry_run:
        mark_run_quarantined(run_id=run_id, reason="Pre-unwind containment lock", status="revoked")
        if run_meta is not None:
            run_meta = dict(run_meta)
            run_meta["status"] = "revoked"

    active_intent_store = intent_store or SpannerIntentStore()
    report = orchestrate_connector_rewind(
        registry=registry,
        intent_store=active_intent_store,
        target_tag=target_tag,
        window_start=window_start,
        run_id=run_id,
        dry_run=dry_run,
        run_meta=run_meta,
        domain_enricher=domain_enricher,
        on_report=None,
    )

    t_end = _utc_now()
    impact = report.get("impact") or {}
    span_res = emit_span(
        ctx=ctx,
        display_name="command_z.remediator.blast_radius_map" if dry_run else "command_z.remediator.safe_unwind",
        start_time=t_start,
        end_time=t_end,
        attributes={
            "command_z.run_id": run_id or target_tag,
            "command_z.dry_run": dry_run,
            "command_z.connectors": len(registry.connectors()),
            "command_z.rewound_items": int(impact.get("total_rewound_items", 0)),
            "command_z.conflicts": int(impact.get("conflicts_held", 0)),
            "command_z.irreversible": int(impact.get("irreversible_actions", 0)),
        },
    )
    if span_res.get("console_url") and not report.get("trace_url"):
        report["trace_url"] = span_res["console_url"]

    if run_id:
        save_rewind_report(run_id, report, mark_rewound=(not dry_run))

    if on_report is not None:
        on_report(report)

    return report
