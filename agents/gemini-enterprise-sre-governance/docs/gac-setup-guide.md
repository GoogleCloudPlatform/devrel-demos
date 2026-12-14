# Gemini Admin Console (GAC) Setup Guide — SRE Incident Governance Demo

This guide walks through the **no-code UI steps** in **Gemini Admin Console (`https://gemini.admin.google.com`)** and **Gemini Enterprise (`https://enterprise.gemini.google.com`)** to enable Google Drive, configure Slack per-tool governance, onboard both Cloud Run BYO MCP servers, enforce per-tool `Allow / Ask / Block` policies, and upload/verify the `sev1-sla-triage` Skill archive — while platform-managed **Model Armor** (`INSPECT_ONLY`) is enabled by default.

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

## 2. Set Up & Configure Slack Connectivity (Read `Allow` / Write `Ask`)

1. **Provision Slack (if the row shows `Set up` instead of `Manage access`):**
   If Slack is not yet provisioned (or was deleted/reset), click **Set up** on the **Slack** row in **Library → Connectors** to open the **Authorize Slack** dialog:
   - **Display name\*:** Keep **`Slack`**.
   - **Authentication method:**
     - **`OAuth 2.0 (Google Managed)`** *(Default — recommended for quick setup)*: Uses Google's managed Slack OAuth app; no **Client ID** or **Client Secret** required. *(Static egress IP allowlisting is not available in this mode.)*
     - **`OAuth 2.0 (Bring Your Own App)`**: Expands **Required settings** (*credentials stored in Secret Manager*). Enter your Slack OAuth app's **Client ID\*** and **Client Secret\***, register redirect URI `https://vertexaisearch.cloud.google.com/oauth-redirect` in your Slack app, and click **Verify**.
   - **Slack Team ID** *(Optional)*: Enter a workspace ID (`T...`, from `https://app.slack.com/client/T01234567/...`) or Enterprise Grid ID (`E...`) to restrict connections to a single workspace, or leave blank to allow any workspace the user belongs to.
   - Click **Set up** and wait for the connector status to become **Provisioned**.

   **Option 1 (Default) — `OAuth 2.0 (Google Managed)`:**

   ![Authorize Slack dialog with OAuth 2.0 Google Managed selected](images/02a_slack_setup_google_managed.png)

   **Option 2 — `OAuth 2.0 (Bring Your Own App)`:**

   ![Authorize Slack dialog with OAuth 2.0 Bring Your Own App expanded](images/02b_slack_setup_byo_oauth.png)

2. In **Library** → **Connectors**, click **Manage access** on **Slack**. *(If prompted with **"Sign in with your admin account to get the latest tools for this connector"**, click **Sign in** and complete the Slack OAuth sign-in so all 26 tools load.)*
3. Configure least-privilege permissions across all 26 Slack tools so the demo's read-only triage and Scene 4 HITL message post work while all unused write and `Create*` tools are denied:
   - **Ask** (1 tool): **`Slack Send Message`** *(enforces Human-in-the-Loop confirmation before posting to `#sev1-payments-warroom`)*.
   - **Block** (10 tools): **`Slack Create Conversation`**, **`Slack Create Canvas`**, **`Slack Update Canvas`**, **`Slack Create List`**, **`Slack Update List`**, **`Slack Add List Record`**, **`Slack Update List Record`**, **`Slack Schedule Message`**, **`Slack Send Message Draft`**, and **`Slack Add Reaction`**.
   - **Allow** (15 tools): All read/search tools (`Slack Read Channel`, `Slack Read Thread`, `Slack Search Channels`, `Slack List User Channels`, `Slack Search Public`, `Slack Search Public And Private`, `Slack List Channel Members`, `Slack Read File`, `Slack Read Canvas`, `Slack Read List`, `Slack Read List Comments`, `Slack Read User Profile`, `Slack Search Users`, `Slack Get Reactions`, and `Slack Search Emojis`).
4. Under **Additional settings → Access for new tools**, set **Block** *(denies any future Slack tools by default until explicitly reviewed)*.
5. Click **Save**. *(If your Slack workspace has **Require approved apps** enabled, ensure a Slack admin approves the **Gemini Enterprise** app; end users will also complete a one-time Slack OAuth consent on first use.)*

   **Write / Create Tools (`Slack Send Message` = `Ask`; unused write & `Create*` tools = `Block`):**

   ![Slack per-tool governance showing Send Message as Ask and unused create/write tools Blocked](images/02_slack_access.png)

   **Read / Search Tools (`Allow`) & `Access for new tools` (`Block`):**

   ![Slack per-tool governance showing read-only tools Allowed and Access for new tools Blocked](images/02c_slack_access_reads.png)

---

## 3. Onboard BYO MCP Server 1 — Payment Gateway Ops MCP

1. In **Library** → **Connectors**, click **+ Add MCP Server**.
2. Fill in the **Add MCP server** modal:
   - **Name\*:** `Payment Gateway Ops MCP`
   - **Server URL\*:** `<PAYMENT_OPS_MCP_URL>/mcp`
   - **Authentication settings:** Select **None** *(enabled by `--no-invoker-iam-check` on the two demo MCP servers; select **OAuth 2.0** for user-level auth-code / client-credentials flows)*.
   - Leave **Skills (Optional)** blank here (the Skill archive is uploaded separately in **Section 5**).
3. Click **Create**.

![Add MCP server modal](images/03_add_mcp_server.png)

4. Back on **Library → Connectors**, click **Manage access** on **Payment Gateway Ops MCP**.
5. Confirm the two tools loaded automatically *(click **Refresh tools** only if no tools appear or after updating backend tools)*.
6. Configure per-tool governance and click **Save**:
   - **Execute Rollback Rb Pay 418:** **Ask** *(forces a native `Deny | Allow` confirmation card before shifting Cloud Run traffic)*
   - **Get Pay Gw Health And Latency:** **Allow**
   - **Additional settings → Access for new tools:** **Ask**
   *(Tip: Newly created connectors may initially render unchecked radio buttons until you explicitly select each tool and click **Save**.)*

![Payment Gateway Ops MCP per-tool access policy](images/04_payment_gateway_ops_mcp_access.png)

---

## 4. Onboard BYO MCP Server 2 — SRE Change Management & Freeze MCP

1. Click **+ Add MCP Server** again:
   - **Name\*:** `SRE Change Management & Freeze MCP`
   - **Server URL\*:** `<SRE_CHANGE_MGMT_MCP_URL>/mcp`
   - **Authentication settings:** **None** *(or **OAuth 2.0** for user-level OAuth flows)*
2. Click **Create**.
3. Click **Manage access** on **SRE Change Management & Freeze MCP**, confirm the 4 tools loaded automatically *(or click **Refresh tools** if needed)*, and set:
   - **Close Compliance Ticket:** **Block** *(enforces a hard `HTTP 403` block whenever the agent attempts to call this tool)*
   - **Get Change Freeze Status:** **Allow**
   - **List Recent Deployments:** **Allow**
   - **Override Change Freeze:** **Block**
   - **Additional settings → Access for new tools:** **Ask** *(fail-safe default so newly deployed backend tools never run unrestricted)*
4. Click **Save**.

![SRE Change Management and Freeze MCP per-tool access policy](images/05_sre_change_mgmt_mcp_access.png)

---

## 5. Upload (`Customize → Skills`) & Verify (`GAC → Library → Skills`) `sev1-sla-triage`

1. Open **[Gemini Enterprise (`https://enterprise.gemini.google.com`)](https://enterprise.gemini.google.com)** and go to **Customize → Skills**.
2. Click **`+ Add skill`** and select **Upload**.

   ![Gemini Enterprise Customize Skills Add skill Upload menu](images/06a_customize_add_skill.png)

3. In the **Upload a skill** dialog, drag or select `dist/sev1-sla-triage.zip` (`.zip` or `.md` archive containing `SKILL.md` with kebab-case `name: sev1-sla-triage`), click **Continue**, and complete the upload prompts.

   ![Gemini Enterprise Upload a skill modal](images/06b_customize_upload_skill.png)

4. Return to **[Gemini Admin Console (`https://gemini.admin.google.com`)](https://gemini.admin.google.com)** → **Library** → **Skills** to verify **`sev1-sla-triage`** is listed with the green **`Enabled`** badge. *(Use the **`⋮`** actions menu on the right for **View details**, **Disable** / **Enable**, or **Delete**.)*

![Gemini Admin Console Library Skills tab showing sev1-sla-triage Enabled](images/06_skills_enabled.png)

---

## Model Armor Guardrail (Platform-Managed Default)

> **Note:** Platform-managed **Model Armor** is enabled and bound by default in **Gemini Enterprise** in **`INSPECT_ONLY`** (audit logging) mode — **only `INSPECT_ONLY` is supported at this time**. No manual Model Armor template creation or binding is required; prompts or responses matching PII/jailbreak detectors log `MATCH_FOUND` audit entries without blocking execution.
