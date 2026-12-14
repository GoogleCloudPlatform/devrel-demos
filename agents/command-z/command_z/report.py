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

"""Generic 3-Bucket Post-Quarantine Blast Radius & Remediation Report builder.

Zero application-domain assumptions (no hardcoded billing/MRR math). Applications can
optionally pass a `domain_enricher` callback to attach domain-specific business metrics
(such as MRR at risk or order value) to the structured JSON and Markdown dossier.
"""

from __future__ import annotations

import datetime
from typing import Any, Callable

from command_z.connector import ConnectorRewindOutcome

__all__ = [
    "DomainEnricher",
    "build_remediation_report",
    "render_markdown_dossier",
]

DomainEnricher = Callable[[dict[str, Any], list[ConnectorRewindOutcome]], dict[str, Any]]


def _summarize_tool_classes(
    agent_trace: list[dict[str, Any]],
    tool_reversibility: dict[str, dict[str, Any]] | None = None,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    rev_map = tool_reversibility or {}
    for entry in agent_trace:
        name = str(entry.get("tool", ""))
        meta = rev_map.get(name) or {}
        cls = str(entry.get("reversibility") or meta.get("reversibility") or "unknown")
        counts[cls] = counts.get(cls, 0) + 1
    return counts


def build_remediation_report(
    *,
    run_id: str | None,
    target_tag: str,
    rewind_tag: str,
    dry_run: bool,
    elapsed_ms: int,
    connector_outcomes: list[ConnectorRewindOutcome],
    run_meta: dict[str, Any] | None = None,
    tool_reversibility: dict[str, dict[str, Any]] | None = None,
    domain_enricher: DomainEnricher | None = None,
    trace_url: str = "",
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a generic 3-bucket remediation dossier from normalized connector outcomes."""
    meta = run_meta or {}
    verdict = meta.get("scanner_verdict") or {}
    trace_meta = meta.get("trace_meta") or {}
    agent_trace = meta.get("agent_trace") or []

    rewound_by_connector: dict[str, list[dict[str, Any]]] = {}
    all_rewound: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    irreversible: list[dict[str, Any]] = []
    live_activity: list[dict[str, Any]] = []
    change_stream_records_scanned = 0

    for outcome in connector_outcomes:
        if outcome.rewound_items:
            rewound_by_connector[outcome.connector_id] = list(outcome.rewound_items)
            all_rewound.extend(outcome.rewound_items)
        conflicts.extend(outcome.conflicts)
        irreversible.extend(outcome.irreversible_items)
        live_activity.extend(outcome.live_activity)
        if "change_stream_records_scanned" in (outcome.metadata or {}):
            change_stream_records_scanned += int(outcome.metadata["change_stream_records_scanned"] or 0)

    connector_summaries = [o.summary_dict() for o in connector_outcomes]

    read_calls = [
        t
        for t in agent_trace
        if str(t.get("reversibility") or (tool_reversibility or {}).get(str(t.get("tool", "")), {}).get("reversibility"))
        == "read_only"
    ]
    read_exposure_note = (
        f"Agent executed {len(read_calls)} read-only call(s) during Turns 1..N. "
        "Data read exposure cannot be undone; inspect outbound egress if sensitive records were read."
        if read_calls
        else "No read-only data calls recorded in agent trace."
    )

    mode = "blast_radius_map" if dry_run else "safe_unwind_applied"
    incident_id = f"inc-{run_id}" if run_id else f"inc-{target_tag.replace(':', '-')}"
    quarantine_info = verdict.get("quarantine") or {
        "quarantine_rule_id": f"gateway-quarantine-{run_id}" if run_id else "manual-revoke",
        "status": meta.get("status") or ("quarantined" if verdict.get("flagged") else "active"),
        "turn_n_plus_1_blocked": bool(
            verdict.get("flagged") or str(meta.get("status") or "") in ("quarantined", "revoked")
        ),
    }

    action_verb = "Mapped ready-to-unwind" if dry_run else "Rewound"
    summary = (
        f"{action_verb} {len(all_rewound)} item(s) across {len(connector_outcomes)} connector(s) "
        f"in {elapsed_ms}ms. {len(conflicts)} conflict(s) held for human review; "
        f"{len(irreversible)} action(s) irreversible or require manual verification."
    )

    ts = generated_at or datetime.datetime.now(datetime.timezone.utc).isoformat()
    resolved_trace_url = trace_url or str(trace_meta.get("trace_url") or "")
    caller_principal = str(trace_meta.get("caller_principal") or "local-agent")

    report: dict[str, Any] = {
        "schema_version": "command-z-remediation/v1",
        "incident_id": incident_id,
        "run_id": run_id,
        "mode": mode,
        "target_tag": target_tag,
        "rewind_tag": rewind_tag,
        "dry_run": dry_run,
        "generated_at": ts,
        "elapsed_ms": elapsed_ms,
        "change_stream_records_scanned": change_stream_records_scanned,
        "caller_principal": caller_principal,
        "trace_id": trace_meta.get("trace_id") or "",
        "trace_url": resolved_trace_url,
        "anomaly_handoff": {
            "anomaly_type": verdict.get("anomaly_type") or ("RUN_ANOMALY" if verdict.get("flagged") else "NONE"),
            "severity": verdict.get("severity") or "unknown",
            "headline": verdict.get("headline") or "",
            "reasons": verdict.get("reasons") or [],
            "quarantine": quarantine_info,
        },
        "impact": {
            "total_rewound_items": len(all_rewound),
            "conflicts_held": len(conflicts),
            "irreversible_actions": len(irreversible),
            "concurrent_live_window_writes": len(live_activity),
            "connectors_evaluated": len(connector_outcomes),
            "tool_calls_by_reversibility": _summarize_tool_classes(agent_trace, tool_reversibility),
        },
        "connectors": connector_summaries,
        "live_window_human_activity": live_activity,
        "read_exposure_note": read_exposure_note,
        "buckets": {
            "rewound_cleanly": {
                "items": all_rewound,
                "by_connector": rewound_by_connector,
            },
            "held_for_human_review": conflicts,
            "irreversible": irreversible,
        },
        "custom_impact_rows": [],
        "custom_sections": [],
        "summary": summary,
    }

    if domain_enricher is not None:
        enriched = domain_enricher(report, connector_outcomes)
        if enriched is not None:
            report = enriched

    report["markdown_report"] = render_markdown_dossier(report)
    return report


def render_markdown_dossier(report: dict[str, Any]) -> str:
    """Render a paste-ready Markdown incident dossier for SCC, PagerDuty, Jira, or Slack."""
    imp = report.get("impact") or {}
    handoff = report.get("anomaly_handoff") or {}
    quar = handoff.get("quarantine") or {}
    buckets = report.get("buckets") or {}
    rw = buckets.get("rewound_cleanly") or {}
    by_connector = rw.get("by_connector") or {}
    conflicts = buckets.get("held_for_human_review") or []
    irrev = buckets.get("irreversible") or []
    live_act = report.get("live_window_human_activity") or []
    connectors = report.get("connectors") or []
    custom_rows = report.get("custom_impact_rows") or []

    mode_label = (
        "BLAST RADIUS MAP (Dry Run - No Writes Applied)"
        if report.get("dry_run")
        else "POST-QUARANTINE SAFE UNWIND APPLIED"
    )

    lines: list[str] = [
        f"# Incident Remediation Dossier: {report.get('incident_id')}",
        "",
        f"**Status:** {mode_label}  ",
        f"**Run ID:** `{report.get('run_id') or report.get('target_tag')}`  ",
        f"**Caller Principal:** `{report.get('caller_principal', 'local-agent')}`  ",
        f"**Quarantine Rule:** `{quar.get('quarantine_rule_id', 'n/a')}` (Turn N+1 blocked: {quar.get('turn_n_plus_1_blocked', True)})  ",
        f"**Generated At:** {report.get('generated_at')} ({report.get('elapsed_ms')} ms)",
    ]
    if report.get("trace_url"):
        lines.append(f"**Cloud Trace:** {report['trace_url']}")

    lines.extend(
        [
            "",
            "## Executive Impact Summary",
            "",
            report.get("summary") or "",
            "",
            "| Metric | Value |",
            "| :--- | :--- |",
        ]
    )
    for label, val in custom_rows:
        lines.append(f"| {label} | {val} |")
    lines.extend(
        [
            f"| Items {'Ready to Unwind' if report.get('dry_run') else 'Unwound Safely'} | {imp.get('total_rewound_items', 0)} |",
            f"| Conflicts Held (Zero Silent Overwrites) | {imp.get('conflicts_held', 0)} |",
            f"| Irreversible / Manual-Check Actions | {imp.get('irreversible_actions', 0)} |",
            f"| Concurrent Writes in Live Window | {imp.get('concurrent_live_window_writes', 0)} |",
            "",
        ]
    )

    if connectors:
        lines.extend(
            [
                "## Registered Recovery Connectors",
                "",
                "| Connector | Declared Capability | Rewound / Planned | Conflicts Held | Irreversible |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for conn in connectors:
            lines.append(
                f"| {conn.get('display_name')} (`{conn.get('connector_id')}`) | "
                f"`{conn.get('capability')}` | {conn.get('rewound_count', 0)} | "
                f"{conn.get('conflicts_count', 0)} | {conn.get('irreversible_count', 0)} |"
            )
        lines.append("")

    if handoff.get("headline"):
        lines.extend(
            [
                "## Anomaly Detection & Quarantine Handoff",
                "",
                f"- **Anomaly Type:** `{handoff.get('anomaly_type')}` (Severity: `{handoff.get('severity')}`)",
                f"- **Detection Summary:** {handoff.get('headline')}",
            ]
        )
        for reason in handoff.get("reasons") or []:
            lines.append(f"- **Finding:** {reason}")
        lines.append("")

    b1_title = (
        "## Bucket 1: Ready for Automatic Safe Unwind"
        if report.get("dry_run")
        else "## Bucket 1: Automatically Unwound Safely"
    )
    lines.extend([b1_title, ""])
    if by_connector:
        for cid, items in by_connector.items():
            lines.append(f"### Connector: `{cid}` ({len(items)} item(s))")
            for item in items:
                label = (
                    item.get("summary_line")
                    or item.get("object_name")
                    or item.get("resource_id")
                    or item.get("target")
                    or item.get("recipient")
                    or item.get("task_id")
                    or f"{item.get('table', 'item')} {item.get('keys', '')}"
                )
                status = item.get("rewind_applied") or item.get("status") or item.get("op") or "ok"
                lines.append(f"- `{label}`: `{status}`")
            lines.append("")
    else:
        lines.extend(["- No clean automatic unwind operations in this run.", ""])

    lines.extend(["## Bucket 2: Conflicts Held for Human Review (Zero Overwrites)", ""])
    if conflicts:
        for c in conflicts:
            target = (
                c.get("unit_id")
                or c.get("account_id")
                or (c.get("keys") or {}).get("object_name")
                or (c.get("keys") or {}).get("resource_id")
                or str(c.get("keys"))
            )
            lines.append(f"- **{c.get('table')} `{target}`**: {c.get('reason')}")
            if c.get("recommended_action"):
                lines.append(f"  - *Next step:* {c['recommended_action']}")
        lines.append("")
    else:
        lines.extend(["- None. Every touched unit matched expected post-run state.", ""])

    lines.extend(["## Bucket 3: Irreversible External Actions & Live-Window Exposure", ""])
    if irrev:
        for x in irrev:
            provider = x.get("provider") or x.get("connector_id") or "External"
            ident = (
                x.get("refund_id")
                or x.get("resource_id")
                or x.get("target")
                or x.get("recipient")
                or x.get("task_id")
                or x.get("item_id")
                or ""
            )
            status = x.get("status") or "irreversible"
            note = x.get("note") or x.get("subject") or ""
            lines.append(f"- **{provider}** `{ident}` (`{status}`): {note}")
        lines.append("")
    else:
        lines.extend(["- 0 irreversible external actions recorded during this run.", ""])

    lines.append(f"- **Read / Data Exposure Note:** {report.get('read_exposure_note')}")
    lines.append("")

    if live_act:
        lines.append("### Concurrent Live-Window Activity to Verify")
        for act in live_act:
            lines.append(
                f"- `{act.get('commit_timestamp')}` | actor `{act.get('actor')}` | "
                f"`{act.get('table')}` `{act.get('mod_type')}` on `{act.get('keys')}`"
            )
        lines.append("")

    for heading, body_lines in report.get("custom_sections") or []:
        lines.append(f"## {heading}")
        lines.append("")
        lines.extend(body_lines)
        lines.append("")

    return "\n".join(lines).strip() + "\n"
