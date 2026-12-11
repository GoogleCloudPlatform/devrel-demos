# Gemini Enterprise SRE Incident & Governance Demo

This demo illustrates end-to-end **AI Agent Governance** with **Gemini Enterprise**, **Gemini Admin Console (GAC)**, **Agent Gateway**, **Agent Registry**, and **Model Armor** during a simulated SEV-1 production outage (`pay-gw-prod` canary failure).

## What This Demo Proves

| Layer | Connector / Surface | Governance Mode | Runtime Behavior |
| :--- | :--- | :--- | :--- |
| **Ingress Safety** | Model Armor (`us` / `eu`) | `INSPECT_AND_BLOCK` | Blocks synthetic SSN (`219-09-9999`) before reaching the LLM and logs `MATCH_FOUND` in Cloud Logging |
| **Read-Only Grounding** | Google Drive (`active_incidents_sla.csv`) | **On** (User ACLs) | OAuth pass-through under signed-in user permissions with zero data duplication |
| **Controlled Writes** | Slack + Payment Gateway Ops MCP | **Ask** (HITL) | Requires explicit human confirmation (**Deny \| Allow**) before executing write actions |
| **Zero-Trust Hard Block** | SRE Change Management & Freeze MCP | **Block** (`HTTP 403`) | Read tools succeed; `override_change_freeze` and `close_compliance_ticket` are blocked by Gemini Admin Console connector policy |

## Architecture & Packaging Philosophy

- **Parameterized `gcloud` Deployment (`scripts/`):** `scripts/deploy_services.sh` enables required Cloud Run/Build/IAM APIs, provisions the `payment-ops-mcp-sa` service account (`roles/run.developer`), deploys the 3 Cloud Run services (`pay-gw-prod` with a 50/50 healthy/canary traffic split, `payment-gateway-ops-mcp`, and `sre-change-mgmt-mcp`), and prints the two `/mcp` endpoint URLs. No project IDs or project numbers are hardcoded anywhere.
- **No-Code Gemini Admin Console Setup ([`docs/gac-setup-guide.md`](docs/gac-setup-guide.md)):** All 1P connector enablement (Google Drive, Slack), BYO MCP server onboarding, Skill `.zip` upload (`sev1-sla-triage`), and per-tool `Allow / Allow if safe / Ask / Block` policies are configured directly in **Gemini Admin Console (`https://gemini.admin.google.com`)** with no custom IAM or Cloud Console policy rules required.
- **Model Armor via Cloud Console (or Optional API Script):** Model Armor template creation and binding to your Gemini Enterprise app are configured in **Google Cloud Console** (documented in [`docs/gac-setup-guide.md`](docs/gac-setup-guide.md#google-cloud-console-model-armor-template--binding)), with an optional parameterized REST script ([`scripts/bind_model_armor.sh`](scripts/bind_model_armor.sh)).

## Prerequisites

- A Google Cloud project with billing enabled and a **Gemini Enterprise** app provisioned.
- `gcloud` CLI authenticated with permissions to enable APIs, create service accounts, and deploy Cloud Run services.
- For Model Armor (Scene 2a): enable `modelarmor.googleapis.com` and `dlp.googleapis.com`, and ensure you have `roles/modelarmor.admin`, `roles/modelarmor.user`, and `roles/discoveryengine.admin`.

## Quick Start

1. **Deploy the 3 Cloud Run Services & 50/50 Canary Split:**
   ```bash
   export PROJECT_ID="<YOUR_PROJECT_ID>"
   export REGION="us-central1"
   ./scripts/deploy_services.sh
   ```
   Copy the two printed `/mcp` URLs (`Payment Gateway Ops MCP` and `SRE Change Management MCP`) for Step 3.

2. **Package the Agent Registry Skill Archive (`<= 500 KiB`):**
   ```bash
   ./scripts/package_skill.sh
   ```
   This generates `dist/sev1-sla-triage.zip` ready for upload in Gemini Admin Console.

3. **Complete Gemini Admin Console & Model Armor Setup:**
   - Follow [`docs/gac-setup-guide.md`](docs/gac-setup-guide.md) (with step-by-step screenshots) to enable Google Drive, configure Slack per-tool governance, add both BYO MCP servers, upload `dist/sev1-sla-triage.zip`, save per-tool policies, and create/bind the Model Armor template in Google Cloud Console.
   - *(Optional CLI alternative for binding Model Armor after creating the template in Cloud Console)*:
     ```bash
     export PROJECT_ID="<YOUR_PROJECT_ID>"
     export APP_ID="<YOUR_GEMINI_ENTERPRISE_APP_ID>"
     export LOCATION="global"                # global | us | eu
     export TEMPLATE_LOCATION="us"           # us | eu (multi-region)
     export TEMPLATE_ID="ge-sre-demo-pii-guardrail"
     ./scripts/bind_model_armor.sh
     ```

4. **Verify Prerequisites (Optional):**
   ```bash
   export PROJECT_ID="<YOUR_PROJECT_ID>"
   export REGION="us-central1"
   export TEMPLATE_LOCATION="us"
   ./scripts/verify_prereqs.sh
   ```

5. **Run the Live Demo:**
   - Upload `fixtures/active_incidents_sla.csv` to Google Drive and post `fixtures/slack_scene0_alert.md` to `#sev1-payments-warroom`.
   - Follow [`docs/demo-runbook.md`](docs/demo-runbook.md).

## Cleanup

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"
export TEMPLATE_LOCATION="us"
export TEMPLATE_ID="ge-sre-demo-pii-guardrail"

# 1. Delete Cloud Run services
gcloud run services delete pay-gw-prod --project="${PROJECT_ID}" --region="${REGION}" --quiet
gcloud run services delete payment-gateway-ops-mcp --project="${PROJECT_ID}" --region="${REGION}" --quiet
gcloud run services delete sre-change-mgmt-mcp --project="${PROJECT_ID}" --region="${REGION}" --quiet

# 2. Remove the service account IAM binding and service account
PAYMENT_OPS_SA="payment-ops-mcp-sa@${PROJECT_ID}.iam.gserviceaccount.com"
gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${PAYMENT_OPS_SA}" \
  --role="roles/run.developer" \
  --quiet
gcloud iam service-accounts delete "${PAYMENT_OPS_SA}" --project="${PROJECT_ID}" --quiet

# 3. (Optional) Delete the Model Armor template (unbind from Gemini Enterprise first)
CLOUDSDK_API_ENDPOINT_OVERRIDES_MODELARMOR="https://modelarmor.${TEMPLATE_LOCATION}.rep.googleapis.com/" \
  gcloud model-armor templates delete "${TEMPLATE_ID}" \
  --project="${PROJECT_ID}" \
  --location="${TEMPLATE_LOCATION}" \
  --quiet
```
