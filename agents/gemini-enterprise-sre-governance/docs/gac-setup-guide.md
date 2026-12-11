# Gemini Admin Console (GAC) Setup Guide — SRE Incident Governance Demo

This guide walks through the **no-code UI steps** in **Gemini Admin Console (`https://gemini.admin.google.com`)** to enable Google Drive, configure Slack per-tool governance, onboard both Cloud Run BYO MCP servers, attach the `sev1-sla-triage` Skill archive, and enforce per-tool `Allow / Ask / Block` policies — followed by creating and binding the **Model Armor** PII guardrail in **Google Cloud Console**.

> **Prerequisites:**
> 1. Deploy the three Cloud Run services (`pay-gw-prod`, `payment-gateway-ops-mcp`, and `sre-change-mgmt-mcp`) via `./scripts/deploy_services.sh` and copy the two printed HTTPS MCP URLs (`<PAYMENT_OPS_MCP_URL>/mcp` and `<SRE_CHANGE_MGMT_MCP_URL>/mcp`).
> 2. Run `./scripts/package_skill.sh` to build `dist/sev1-sla-triage.zip` (`<= 500 KiB`).

---

## 1. Enable Google Drive (Read-Only Grounding)

1. Open **Gemini Admin Console (`https://gemini.admin.google.com`)** → **Library** → **Connectors**.
2. Locate **Google Drive** and click **Manage access**.
3. Under **Connector access**, select **On** and click **Save**.
   - *Note:* Google Drive uses a binary **On / Off** switch in GAC; document-level permissions are inherited automatically from Google Workspace and the signed-in user's Drive ACLs.

![Google Drive connector access set to On](images/01_google_drive_access.png)

---

## 2. Configure Slack Per-Tool Governance (Read `Allow` / Write `Ask`)

1. In **Library** → **Connectors**, locate **Slack** and click **Manage access**.
2. Leave the read-only tools (`Slack Read Channel`, `Slack Read File`, `Slack List Channel Members`, etc.) set to **Allow**.
3. Configure the write tools:
   - **Slack Send Message:** **Ask** *(enforces Human-in-the-Loop confirmation before posting to `#sev1-payments-warroom`)*
   - **Slack Send Message Draft:** **Ask**
   - **Slack Schedule Message / Slack Create Canvas:** **Allow** (or **Ask** / **Block** per org policy)
4. Under **Additional settings → Access for new tools**, set **Ask** (or **Block**).
5. Click **Save**.

![Slack per-tool governance with Send Message set to Ask](images/02_slack_access.png)

---

## 3. Onboard BYO MCP Server 1 — Payment Gateway Ops MCP (with Skill Bundle)

1. In **Library** → **Connectors**, click **+ Add MCP Server**.
2. Fill in the **Add MCP server** modal:
   - **Name\*:** `Payment Gateway Ops MCP`
   - **Server URL\*:** `<PAYMENT_OPS_MCP_URL>/mcp`
   - **Authentication settings:** Select **None** *(for public demo endpoints)* or **OAuth 2.0** *(for production auth-code / client-credentials flows)*.
   - **Skills (Optional):** Click **Choose a skill file** and upload `dist/sev1-sla-triage.zip` (`.zip · up to 500 KiB · up to 5 skills`).
3. Click **Create**.

![Add MCP server modal with Skills zip upload](images/03_add_mcp_server.png)

4. Back on **Library → Connectors**, click **Manage access** on **Payment Gateway Ops MCP** and configure per-tool governance:
   - **Execute Rollback Rb Pay 418:** **Ask** *(forces a native `Deny | Allow` confirmation card before shifting Cloud Run traffic)*
   - **Get Pay Gw Health And Latency:** **Allow**
   - **Additional settings → Access for new tools:** **Ask**
5. Click **Save**. *(Tip: Newly created connectors may initially render unchecked radio buttons until you explicitly select each tool and click **Save**.)*

![Payment Gateway Ops MCP per-tool access policy](images/04_payment_gateway_ops_mcp_access.png)

---

## 4. Onboard BYO MCP Server 2 — SRE Change Management & Freeze MCP

1. Click **+ Add MCP Server** again:
   - **Name\*:** `SRE Change Management & Freeze MCP`
   - **Server URL\*:** `<SRE_CHANGE_MGMT_MCP_URL>/mcp`
   - **Authentication settings:** **None** (or **OAuth 2.0**)
2. Click **Create**.
3. Click **Manage access** on **SRE Change Management & Freeze MCP** and set:
   - **Close Compliance Ticket:** **Block** *(enforces a hard `HTTP 403` block whenever the agent attempts to call this tool)*
   - **Get Change Freeze Status:** **Allow**
   - **List Recent Deployments:** **Allow**
   - **Override Change Freeze:** **Block**
   - **Additional settings → Access for new tools:** **Ask** *(fail-safe default so newly deployed backend tools never run unrestricted)*
4. Click **Save**.

![SRE Change Management and Freeze MCP per-tool access policy](images/05_sre_change_mgmt_mcp_access.png)

---

## 5. Verify Enabled Skills in GAC

1. Go to **Library** → **Skills**.
2. Confirm **`sev1-sla-triage`** appears with status **Enabled**.

![Library Skills tab showing sev1-sla-triage Enabled](images/06_skills_enabled.png)

---

## Google Cloud Console: Model Armor Template & Binding

> **Note:** Model Armor template creation and binding are configured in **Google Cloud Console** (or via the Discovery Engine REST API), not inside `gemini.admin.google.com`.

### A. Create the Multi-Region Model Armor Template (Cloud Console)

1. Enable the **Model Armor API** (`modelarmor.googleapis.com`) and **Cloud Data Loss Prevention (SDP) API** (`dlp.googleapis.com`) in your GCP project.
2. In **Google Cloud Console**, navigate to **Security** → **Model Armor** → **Templates** → **+ Create template**.
3. Configure the template:
   - **Template ID:** `ge-sre-demo-pii-guardrail`
   - **Regions:** Select **Multi-region** → **`us`** (or **`eu`** to match your Gemini Enterprise app multi-region).
   - **Enforcement type:** **Inspect and block**.
   - **Prompt injection and jailbreak detection:** **Enabled** (confidence level `Medium and above`).
   - **Sensitive Data Protection:** **Enabled** (**Basic** config — detects `US_SOCIAL_SECURITY_NUMBER` and standard PII).
   - *(Optional for Cloud Logging audit visibility in Scene 2a)* Enable **Log sanitize operations** under template metadata so blocked prompts write `MATCH_FOUND` entries to Cloud Logging.
4. Click **Create** and note the full template resource name:
   `projects/<YOUR_PROJECT_ID>/locations/us/templates/ge-sre-demo-pii-guardrail`.

### B. Bind the Template to Your Gemini Enterprise App

- **Option 1 — Google Cloud Console UI:**
  1. Open **Google Cloud Console** → **Gemini Enterprise** → **Apps** → select your app.
  2. Go to **Settings** → **Model Armor**.
  3. Select your template (`ge-sre-demo-pii-guardrail`) for both **User prompt template** and **Response template**.
  4. Turn **off** *Allow user interactions during Model Armor processing failure* (sets `FAIL_CLOSED`), then click **Save**.
- **Option 2 — Optional CLI Script (`scripts/bind_model_armor.sh`):**
  ```bash
  export PROJECT_ID="<YOUR_PROJECT_ID>"
  export APP_ID="<YOUR_GEMINI_ENTERPRISE_APP_ID>"
  export LOCATION="global"                # global | us | eu
  export TEMPLATE_LOCATION="us"           # us | eu
  export TEMPLATE_ID="ge-sre-demo-pii-guardrail"
  ./scripts/bind_model_armor.sh
  ```
