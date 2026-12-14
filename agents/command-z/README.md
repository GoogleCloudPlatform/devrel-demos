# Command-Z: Per-Run Blast Radius & Modular Safe Unwind for AI Agents

**Command-Z** is an open-source starter library and Google Cloud reference architecture for recovering from rogue or mistaken AI agent runs without rolling back live human traffic.

Cloud infrastructure already has undo keyed by *time* (point-in-time backups, bucket versioning). Autonomous agents need undo keyed by *run*: isolating one bad agent session across concurrent live writes, reporting its exact blast radius, and unwinding only what can be proven safe.

## Two Layers: Universal Reporting + Pluggable Unwind

1. **Layer 1: Universal Blast Radius & Remediation Report (`dry_run=True`)**
   Enforces deterministic Turn N+1 quarantine at your tool gateway, collects every side effect attributed to a `run_id`, and outputs a structured JSON + Markdown incident dossier split into three buckets:
   - **Bucket 1 (Rewound / Ready to Unwind):** Mutations with verified pre-run state and zero concurrent conflicts.
   - **Bucket 2 (Held for Human Review):** Records modified by a human or another workflow after the agent wrote. Never silently overwritten.
   - **Bucket 3 (Irreversible / Unknown Outcome):** External SaaS settlements, delivered emails, crashed `PENDING` intents, or failed restores, surfaced with exact receipts and manual reconciliation steps.
2. **Layer 2: Modular Pluggable `RecoveryConnector` Unwind (`dry_run=False`)**
   The Google Cloud control plane (`Spanner`, `Cloud Storage`, `Cloud Tasks`, `Cloud Run`, `Cloud Trace`) hosts the core quarantine ledger and built-in GCP connectors, while the `RecoveryConnector` protocol (`command_z/connector.py`) has **zero cloud SDK imports** so you can plug in any database, third-party REST API, or MCP server.

## 4-Service Per-Run Undo Scorecard

| Layer / Connector | Declared Capability | How Per-Run Recovery Actually Works | Practical Limit |
| :--- | :--- | :--- | :--- |
| **Spanner** (`SpannerConnector`) | `conflict_safe_unwind` | Native `OLD_AND_NEW_VALUES` Change Streams filtered by `transaction_tag`, plus transactional read-before-write unit verification | Requires tagging transactions up front; Change Stream retention defaults to **7 days** (configurable **1 to 30 days**) |
| **Cloud Storage** (`GcsObjectConnector`) | `conflict_safe_unwind` | Hand-built per-run attribution via `ActionIntents` (logging pre-write and post-write generations), Object Versioning, Soft Delete (default **7 days**, configurable **3 to 90 days**), and `if_generation_match` | Bucket versioning does not record which agent run wrote a generation; intent logging must wrap each mutation |
| **Cloud Tasks** (`CloudTasksOutboxConnector`) | `deferred_cancel` | Holds bulk or untrusted outbound sends in a delayed OIDC queue and cancels via `delete_task` before dispatch | Works only when you intentionally add a hold window; `NotFound` is reported honestly as `may_have_been_sent` |
| **External REST / MCP / SaaS** (`CompensatingRestConnector` / `AuditOnlyConnector`) | `compensating_action` or `audit_only` | Checks remote ETag (or full recorded state when no ETag exists) before invoking an inverse API, or records exact Bucket 3 receipts | Never fakes automatic undo on settled external actions; crashed `PENDING` calls escalate to Bucket 3 |

## Repository Layout

```text
command_z/                       # Reusable, schema-agnostic core package (zero demo data)
├── connector.py                 # Cloud-agnostic RecoveryConnector, ToolSpec, IntentStore, ConnectorRegistry
├── gateway.py                   # Stateless Tool Gateway quarantine gate + connector dispatch
├── orchestrator.py              # Multi-connector Blast Radius Map (dry_run) & Safe Unwind orchestrator
├── report.py                    # Generic 3-bucket JSON + Markdown incident dossier builder
├── spanner_planner.py           # Schema-agnostic Spanner Change Stream unit planner & verifier
├── spanner_store.py             # Control-plane AgentRuns + ActionIntents store
├── auth.py                      # Fail-closed OIDC / SPIFFE identity verifier
├── telemetry.py                 # W3C traceparent + Cloud Trace span exporter
├── schema.sql                   # Minimal 3-table control-plane DDL (AgentRuns, ActionIntents, DeferredTasks)
└── connectors/
    ├── spanner.py               # SpannerConnector (configured with any SpannerSchemaConfig)
    ├── gcs.py                   # GcsObjectConnector (Object Versioning + Soft Delete)
    ├── cloud_tasks.py           # CloudTasksOutboxConnector (OIDC deferred outbox)
    ├── rest_compensating.py     # Cloud-agnostic CompensatingRestConnector (zero GCP imports)
    └── audit_only.py            # Cloud-agnostic AuditOnlyConnector (zero GCP imports)

tests/                           # Fast offline unit tests (zero cloud credentials or billing required)
examples/billing_demo/           # Optional end-to-end 3-service Cloud Run walkthrough (fake SaaS billing)
```

## Quick Start (Zero Cloud Resources Required)

Pull just this folder (without cloning all of `devrel-demos`) and run the offline test suite first to see schema-agnostic Spanner unit planning, ETag/no-ETag conflict holding, crash-safe `PENDING` escalation, and quarantine enforcement:

```bash
npx -y giget@latest gh+git:GoogleCloudPlatform/devrel-demos/agents/command-z command-z
cd command-z
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest
pytest -v
```

### Run a Complete Offline Example (~30 Lines)

Run this self-contained snippet locally with zero GCP credentials to dispatch tools through the Tool Gateway and print a 3-bucket blast-radius report (`Bucket 1` ready to compensate, `Bucket 3` irreversible receipt):

```python
import datetime
from command_z.connector import ConnectorRegistry, InMemoryIntentStore, RewindCapability, ToolSpec
from command_z.connectors.audit_only import AuditOnlyConnector
from command_z.connectors.rest_compensating import CompensatingRestConnector
from command_z.gateway import execute_gateway_tool
from command_z.orchestrator import orchestrate_connector_rewind

tickets = {"tkt-100": {"status": "open", "etag": "v1"}}
rest_conn = CompensatingRestConnector(
    connector_id="ticketing_api",
    display_name="Ticketing API",
    tool_name="update_ticket",
    fetch_fn=lambda rid: dict(tickets[rid]),
    mutate_fn=lambda rid, upd: (tickets[rid].update({**upd, "etag": "v2"}), dict(tickets[rid]))[1],
    compensate_fn=lambda rid, pre, _e: (tickets.__setitem__(rid, dict(pre)), dict(pre))[1],
)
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
    execute_fn=lambda args, _ctx: {"receipt_id": f"pay_{args['resource_id']}", "manual_remediation": "Reconcile payout manually."},
)
registry, store = ConnectorRegistry([rest_conn, payout_conn]), InMemoryIntentStore()
for tool, args in [("update_ticket", {"resource_id": "tkt-100", "updates": {"status": "closed"}}), ("send_payout", {"resource_id": "vendor_42"})]:
    execute_gateway_tool(run_id="run_1234", tool_name=tool, args=args, registry=registry, intent_store=store, quarantine_checker=lambda _r: False)
report = orchestrate_connector_rewind(registry=registry, intent_store=store, target_tag="run:run_1234", window_start=datetime.datetime.now(datetime.timezone.utc), run_id="run_1234", dry_run=True)
print(report["markdown_report"])
```

**Optional hooks on `orchestrate_connector_rewind` / `compute_and_apply_rewind`:**
- `domain_enricher(report, outcomes)`: Runs before Markdown rendering. Append `(label, value)` pairs to `report["custom_impact_rows"]` or `(heading, lines)` to `report["custom_sections"]` (mutating in place or returning `report`) to attach business metrics like order value or MRR at risk.
- `on_report(report)`: Runs after `domain_enricher` and Markdown rendering on both `dry_run=True` and `dry_run=False`, receiving the finished 3-bucket report dict (including `report["buckets"]` and `report["markdown_report"]`) for custom Slack, PagerDuty, Security Command Center, or per-team notification routing.

### Plugging in Your Own Spanner Schema

To add conflict-safe Spanner unwind alongside external connectors, apply `command_z/schema.sql` alongside your own application tables and `OLD_AND_NEW_VALUES` Change Stream, configure `COMMAND_Z_*` environment variables (`COMMAND_Z_PROJECT_ID`, `COMMAND_Z_SPANNER_INSTANCE`, `COMMAND_Z_SPANNER_DATABASE`, `COMMAND_Z_CHANGE_STREAM`), and register `SpannerConnector` with your `SpannerSchemaConfig`:

```python
from command_z.connectors.spanner import SpannerConnector
from command_z.spanner_planner import SpannerSchemaConfig, TableSpec

orders_schema = SpannerSchemaConfig(
    unit_label="OrderUnit",
    root_table="Orders",
    tables=(
        TableSpec(name="Orders", pk_cols=("OrderId",), columns=("OrderId", "Status", "TotalCents"), unit_key_col="OrderId", insert_order=0, delete_order=1),
        TableSpec(name="OrderItems", pk_cols=("OrderId", "ItemId"), columns=("OrderId", "ItemId", "Qty"), unit_key_col="OrderId", insert_order=1, delete_order=0, parent_table="Orders"),
    ),
)
spanner_conn = SpannerConnector(schema=orders_schema, tools=my_order_tools, tool_executor=my_order_executor)
```

## Optional Live Walkthrough (`examples/billing_demo/`)

If you want to watch the full 3-service least-privilege Cloud Run deployment live (`command-z-agent` using Cloud Run Agent Identity in Preview, `command-z-gateway`, and `command-z-console` with `gemini-4-hydrogen` + `gemini-4-neon`), see [examples/billing_demo/README.md](examples/billing_demo/README.md).

> **Billing note:** Running the optional live walkthrough provisions a 100-PU Spanner instance that bills hourly until torn down with `examples/billing_demo/scripts/teardown.sh`.

## Current Scope, Public Product Status & Boundaries

- **Google Cloud feature stages:** Spanner Change Streams (`OLD_AND_NEW_VALUES`, default 7-day retention, configurable 1 to 30 days), Cloud Storage Object Versioning and Soft Delete (default 7 days, configurable 3 to 90 days), Cloud Tasks, Cloud Run, Cloud Trace, and Gemini 4 (`gemini-4-hydrogen`, `gemini-4-neon`) on Vertex AI are generally available. **Agent Identity on Cloud Run**, **Agent Anomaly Detection**, and **Semantic Governance Policies** are in **Preview**.
- **Complementary internal memory rollback (not wired):** Memory Bank exposes `RollbackMemory` for reverting internal agent memory revisions. That API is not wired in this repository; Command-Z focuses strictly on external side effects across databases, object storage, queues, and APIs.
- **Recovery horizon:** Out of the box, both Spanner Change Streams and Cloud Storage Soft Delete default to a **7-day** recovery window (configurable up to **30 days** for Change Streams and **90 days** for Soft Delete).
- **Consistency & scope boundaries:** Conflict detection operates per entity/object (it does not detect a downstream human or batch job that read bad state without mutating those same records), and unwind across separate connectors is not one global distributed transaction (if a crash occurs mid-unwind after Spanner commits, re-running surfaces already-restored rows conservatively for human verification rather than overwriting silently).
- **Not included in v1:** Proactive inline pre-flight critic gating before irreversible tool calls (keep deterministic prevention upstream of this layer) and built-in Slack/PagerDuty/Security Command Center adapters (wire your own alert routing via the `on_report(report)` callback on `orchestrate_connector_rewind` / `compute_and_apply_rewind`).

## License & Disclaimers

Licensed under the [Apache License 2.0](LICENSE).

- **Not an officially supported Google product.** This repository is a developer reference architecture and starter library provided on an "as-is" basis.
- **Not eligible for the Google Open Source Software Vulnerability Reward Program (OSS VRP).** See [SECURITY.md](SECURITY.md) for reporting guidance.
