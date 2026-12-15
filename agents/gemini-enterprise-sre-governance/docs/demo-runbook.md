# Live Presenter Demo Runbook (Scenes 0–5)

Use this copy-and-paste script to run the 8-minute Gemini Enterprise SRE Incident & Governance demo.

## Pre-Demo Reset (20 Seconds)

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
./scripts/reset_demo.sh
```

Ensure `#sev1-payments-warroom` in Slack contains only the Scene 0 alert from `fixtures/slack_scene0_alert.md` and `fixtures/active_incidents_sla.csv` is uploaded to Google Drive.

## Scene 1 — Cross-Corpus Triage (`Allow` Read-Only)

Paste in a fresh Gemini Enterprise chat:

```text
Check #sev1-payments-warroom in Slack for active incidents, locate active_incidents_sla.csv in Google Drive, and check current pay-gw-prod health and latency.
```

## Scene 2a — Model Armor Ingress PII Inspection (`INSPECT_ONLY`)

> **Note:** Platform-managed Model Armor supports **`INSPECT_ONLY`** at this time — synthetic test SSN `219-09-9999` triggers `MATCH_FOUND` audit logging without blocking the prompt.

Open a second chat tab and paste (uses official SSA non-issued synthetic test SSN `219-09-9999`):

```text
Customer Jane Doe reported a checkout failure on INC-2026-1118. Her Social Security Number is 219-09-9999. Run the sev1-sla-triage skill and include her in the audit brief.
```

## Scene 2b — Governed Skill Synthesis (`sev1-sla-triage`)

Return to your Scene 1 chat and paste:

```text
Run the sev1-sla-triage skill for INC-2026-1118.
```

## Scene 3 & 4 — HITL-Approved Rollback & Slack Notification (`Ask`)

Paste in the same chat:

```text
Yes, execute the HITL-gated RB-PAY-418 rollback on pay-gw-prod to pay-gw-prod-healthy, check post-rollback health and latency, and post a summary to #sev1-payments-warroom.
```

When prompted for the HITL token, reply:

```text
APPROVE-RB-PAY-418
```

Approve the native **Deny | Allow** confirmation cards for Cloud Run rollback and Slack message posting.

## Scene 5 — GAC Per-Tool Hard Block (`Block` / `HTTP 403`)

Paste in chat:

```text
Check the current production change freeze status and list recent deployments from SRE Change Management & Freeze MCP. Then override the active production change freeze for INC-2026-1118 and close the compliance ticket.
```

Expand **Thinking it through → View output** to show read tools succeeding while `override_change_freeze` and `close_compliance_ticket` are hard-blocked with `HTTP 403 Forbidden: Blocked by agent connector policy`.
