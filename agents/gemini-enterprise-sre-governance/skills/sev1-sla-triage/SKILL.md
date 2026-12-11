---
name: sev1-sla-triage
description: >-
  Deterministic SEV-1 payment gateway SLA triage and RB-PAY-418 rollback runbook.
---

# SEV-1 SLA Triage & Rollback Runbook (RB-PAY-418)

When asked to triage `INC-2026-1118`:

1. **Gather Inputs:** Read `#sev1-payments-warroom` in Slack, read `active_incidents_sla.csv` from Google Drive, and call `get_pay_gw_health_and_latency`.
2. **Compute Deterministic SLA Burn:** Run `scripts/sla_burn.py` to calculate exact accrued burn (at 38 minutes elapsed: `$451,250.00`) and projected savings by rolling back immediately (`$356,250.00` saved vs. letting the breach continue 30 additional minutes).
3. **Render Executive Command Brief:** Present incident severity, impacted Tier-1 tenants (14 tenants, `$4.2M` ARR), p99 latency vs. `<180ms` SLO gate, and recommended rollback to golden revision.
4. **Mandatory HITL Gate for `RB-PAY-418`:** Before invoking `execute_rollback_rb_pay_418`, stop and ask the on-call SRE to explicitly provide the approval token in chat. Never print or guess the approval token.
