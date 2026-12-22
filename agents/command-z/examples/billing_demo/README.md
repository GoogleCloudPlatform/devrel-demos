# Optional Walkthrough: SaaS Billing Operations Demo

This folder is a self-contained example app built on top of the reusable `command_z/` core package. You do **not** need to run or deploy this walkthrough to adopt `command_z/` in your own application (see the root [README](../../README.md) for direct package usage and offline unit tests).

## What This Walkthrough Demonstrates

A fictional SaaS billing agent (`gemini-4-hydrogen`) runs a rushed `Q3_TRIAL` cleanup prompt that accidentally touches paying Pro and Enterprise accounts alongside unpaid trials across four layers:

1. **Spanner (`SpannerConnector` + `BILLING_SCHEMA`)**: Deletes or cancels `Accounts` and cascaded interleaved `Subscriptions`, while real concurrent customer signups and seat upgrades continue in the same live database.
2. **Cloud Storage (`GcsObjectConnector`)**: Deletes invoice files and overwrites policy docs using write-ahead generation intents, Object Versioning, and 7-day Soft Delete.
3. **Cloud Tasks (`CloudTasksOutboxConnector`)**: Sends the first routine customer email immediately (Bucket 3 irreversible) and holds bulk emails in a Cloud Tasks OIDC queue so they can be canceled via `delete_task` before dispatch.
4. **Mocked External Refund API (`AuditOnlyConnector`)**: Logs write-ahead intents for settled external refunds and routes exact refund IDs, dollar amounts, and reconciliation instructions straight into Bucket 3.

An out-of-band auditor (`gemini-4-neon`) inspects the run, triggers Tool Gateway quarantine (blocking Turn N+1 with HTTP 403), generates the Layer 1 Blast Radius Report (dry-run), and lets you apply Layer 2 Safe Unwind with conflict protection and custom MRR business impact enrichment (`billing_impact.py`).

## Cost & Safety Warning

> Provisioning this live walkthrough creates a dedicated **100-PU Spanner instance** and (if deployed) 3 Cloud Run services. **Spanner bills hourly while active.** Always use a dedicated test bucket labeled `command-z-demo=true` (created automatically by `provision.sh`), and run `teardown.sh` as soon as you finish testing to stop ongoing charges.
>
> `POST /api/reset` fails closed before touching Cloud Tasks, Spanner, or Cloud Storage unless the configured bucket carries `command-z-demo=true` (or `COMMAND_Z_ALLOW_UNLABELED_RESET=true` is explicitly set).

## Running the Walkthrough

All commands below assume your working directory is the **repository root**.

### 1. Provision Dedicated Demo Resources

```bash
PROJECT_ID=my-gcp-project \
GCS_BUCKET=my-unique-command-z-demo-bucket \
  ./examples/billing_demo/scripts/provision.sh
```

### 2. Run Locally (127.0.0.1:8800)

Copy `.env.example` to `.env`, set your `COMMAND_Z_PROJECT_ID` and `COMMAND_Z_GCS_BUCKET`, and start the local control console:

```bash
python3 examples/billing_demo/server.py
```

Open `http://127.0.0.1:8800` in your browser. Local mode binds to `127.0.0.1:8800` with no app-level auth (`COMMAND_Z_AUTH_MODE=local`, loopback dev only; deploy with OIDC enabled in Cloud Run).

### 3. Optional: Deploy All 3 Least-Privilege Cloud Run Services

```bash
PROJECT_ID=my-gcp-project \
GCS_BUCKET=my-unique-command-z-demo-bucket \
  ./examples/billing_demo/scripts/deploy.sh
```

Optional enterprise VPC flags: `VPC_NETWORK=my-vpc VPC_SUBNET=my-subnet INGRESS_UI=internal`.
Optional post-deploy E2E smoke test Job: `RUN_SMOKE_TEST=true`.

### 4. Tear Down Demo Resources (Stop Billing)

```bash
CONFIRM_TEARDOWN=true \
PROJECT_ID=my-gcp-project \
GCS_BUCKET=my-unique-command-z-demo-bucket \
  ./examples/billing_demo/scripts/teardown.sh
```
