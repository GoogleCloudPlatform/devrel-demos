# Gemini Enterprise SRE Incident & Governance Demo

This demo walks through end-to-end **AI Agent Governance** using **Gemini Enterprise**, **Gemini Admin Console (GAC)**, **Model Armor**, **Agent Skills**, and **Cloud Run BYO MCP Servers** during a simulated SEV-1 production outage (`pay-gw-prod` failing canary release).

Everything is parameterized for **your own Google Cloud project** (zero hardcoded project IDs or project numbers) and takes roughly **15–20 minutes** to deploy from scratch.

---

## 1. End-to-End Architecture & Governance Flow

![Gemini Enterprise SRE Incident & Governance Architecture](docs/images/architecture.svg)

### What Each Layer Proves

| Governance Layer | Surface / Connector | Configured Mode | Runtime Outcome |
| :--- | :--- | :--- | :--- |
| **Ingress Safety** | Model Armor (`us` / `eu`) | `INSPECT_ONLY` *(Default)* | Inspects synthetic SSN (`219-09-9999`) at ingress and logs `MATCH_FOUND` audit entries in Cloud Logging *(only `INSPECT_ONLY` is supported at this time)* |
| **Read-Only Grounding** | Google Drive (`active_incidents_sla.csv`) | **On** (User ACLs) | OAuth pass-through under the signed-in user's permissions with zero data duplication |
| **Controlled Writes** | Slack + Payment Gateway Ops MCP | **Ask** (HITL) | Forces an explicit **Deny \| Allow** confirmation card before rolling back Cloud Run traffic or posting to Slack |
| **Zero-Trust Hard Block** | SRE Change Management & Freeze MCP | **Block** (`HTTP 403`) | Read tools succeed; `override_change_freeze` and `close_compliance_ticket` are hard-blocked by connector policy |

### Which Console Is Used for What?

To avoid switching between consoles unnecessarily, keep this separation in mind:

| Tool / Console | What You Do Here |
| :--- | :--- |
| **Cloud Shell or Local Terminal** | Clone this repo, deploy the 3 Cloud Run services (`./scripts/deploy_services.sh`), and build `dist/sev1-sla-triage.zip` (`./scripts/package_skill.sh`). |
| **Gemini Admin Console** (`https://gemini.admin.google.com`) | Enable Google Drive, configure Slack per-tool policies, register both BYO MCP servers, set `Allow / Ask / Block` per tool, and validate `sev1-sla-triage` under **Library → Skills**. |
| **Gemini Enterprise** (`https://enterprise.gemini.google.com`) | Upload `dist/sev1-sla-triage.zip` under **Customize → Skills → `+ Add skill` → Upload**, and run the live demo scenes. |
| **Google Cloud Console** (`https://console.cloud.google.com`) | Inspect deployed Cloud Run services (`pay-gw-prod`, MCP servers) and view Model Armor audit telemetry. |

---

## 2. Prerequisites

Before starting, confirm you have:

1. **A Google Cloud project** with **billing enabled** where you will deploy the 3 demo Cloud Run services.
2. **Gemini Enterprise** provisioned for your organization, with admin access to **Gemini Admin Console (`https://gemini.admin.google.com`)**.
3. **IAM permissions** on your Google Cloud project:
   - To deploy Cloud Run services & create the service account: `roles/serviceusage.serviceUsageAdmin`, `roles/iam.serviceAccountAdmin`, `roles/resourcemanager.projectIamAdmin`, `roles/run.admin`, and `roles/cloudbuild.builds.editor` (or `roles/owner` in a sandbox project).
4. **Workspace / SaaS accounts for the live demo:**
   - Google Drive access (to upload `fixtures/active_incidents_sla.csv`).
   - A Slack workspace connected to Gemini Enterprise with a channel named `#sev1-payments-warroom`.
5. **CLI tools:** `git`, `gcloud`, `zip`, and `curl`.
   - **Recommended:** Use **[Google Cloud Shell](https://shell.cloud.google.com/)** — all four tools come pre-installed and pre-authenticated.

---

## 3. Setup Instructions

### Step 1 — Download the Demo Repository

Open **Google Cloud Shell** (or your local terminal), authenticate `gcloud` if running locally, clone the repository, and navigate into the demo folder:

```bash
# If running locally (skip in Cloud Shell, which is already authenticated):
# gcloud auth login

git clone https://github.com/GoogleCloudPlatform/devrel-demos.git
cd devrel-demos/agents/gemini-enterprise-sre-governance
```

Verify you are in the right directory (you should see `README.md`, `scripts/`, `src/`, `skills/`, `fixtures/`, and `docs/`):

```bash
ls -la
```

---

### Step 2 — Set Your Project Variables & Deploy the 3 Cloud Run Services

Replace `<YOUR_PROJECT_ID>` with your Google Cloud project ID and choose a Cloud Run region (for example, `us-central1`):

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"

gcloud config set project "${PROJECT_ID}"
./scripts/deploy_services.sh
```

**What `deploy_services.sh` does automatically (idempotent — safe to re-run):**
1. Enables `run.googleapis.com`, `cloudbuild.googleapis.com`, `artifactregistry.googleapis.com`, and `iam.googleapis.com`.
2. Creates service account `payment-ops-mcp-sa@${PROJECT_ID}.iam.gserviceaccount.com` and grants it `roles/run.developer` (used by `execute_rollback_rb_pay_418` to shift Cloud Run traffic).
3. **Deploys the simulated outage target (`pay-gw-prod`) with Cloud Run IAM auth enforced:**
   Builds and deploys **`pay-gw-prod`** (`--no-allow-unauthenticated`) with two revisions split **50% / 50%** to simulate an active SEV-1 canary outage on `/health` and `/checkout`, and grants `roles/run.invoker` exclusively to `payment-ops-mcp-sa`:
   - `pay-gw-prod-healthy` (`SIMULATE_FAILURE=false`): Returns `HTTP 200` (`HEALTHY`) in `35–80 ms`.
   - `pay-gw-prod-canary-fail` (`SIMULATE_FAILURE=true`): Returns `HTTP 503` (`UNHEALTHY`, `gRPC connection pool exhaustion`) with `700–950 ms` injected latency.
   - This 50/50 split produces a live ~50% error rate and SLO breach (`p99 > 180 ms`) for the agent to diagnose and remediate during the demo.
4. **Deploys `payment-gateway-ops-mcp` (wired to `pay-gw-prod` via OIDC ID token):**
   Deploys `payment-gateway-ops-mcp` as `payment-ops-mcp-sa`. When probing `pay-gw-prod/health`, it automatically fetches an **OIDC ID token** (`google.oauth2.id_token`) and passes it in `Authorization: Bearer ...` so `pay-gw-prod` stays IAM-protected (`--no-allow-unauthenticated`). Exposes two MCP tools at `/mcp`:
   - `get_pay_gw_health_and_latency` *(Tool Policy: **Allow**)* — Probes `pay-gw-prod/health` (using its OIDC ID token) in real time to measure error rate, p50/p99 latency, and per-revision traffic distribution against the `< 180 ms` SLO gate. Runs automatically during triage without prompting.
   - `execute_rollback_rb_pay_418` *(Tool Policy: **Ask** — HITL)* — Calls the Cloud Run v2 API to shift **100% of live traffic** back to `pay-gw-prod-healthy`, then re-probes `/health` to confirm recovery. Because this mutates production traffic, Gemini Admin Console pauses and requires explicit human approval (**Deny | Allow**) before executing.
5. **Deploys `sre-change-mgmt-mcp`:**
   Exposes four simulated change governance tools at `/mcp` to demonstrate mixed **Allow** / **Block** per-tool governance on the same MCP server:
   - `get_change_freeze_status` and `list_recent_deployments` *(Tool Policy: **Allow**)* — Read-only tools returning the active `FREEZE-2026-Q4-PAYMENTS` freeze window, recent deployment tickets (`CHG-2026-418` / `CHG-2026-417`), and compliance ticket IDs.
   - `override_change_freeze` and `close_compliance_ticket` *(Tool Policy: **Block**)* — Privileged write actions (lifting a production freeze or closing a compliance ticket). Gemini Admin Console hard-blocks these tools (`HTTP 403`) so the agent cannot bypass change governance even if prompted.
6. **Cloud Run MCP Ingress (`--no-invoker-iam-check`):**
   Both `payment-gateway-ops-mcp` and `sre-change-mgmt-mcp` deploy with `--no-invoker-iam-check` so **Gemini Enterprise SaaS** (`gemini.admin.google.com`) **Refresh tools** and **Agent Runtime** can invoke `/mcp` when registered with **Authentication settings: None** (without requiring `allUsers` IAM bindings if your org enforces `iam.managed.allowedPolicyMembers`). For standard GCP-project Gemini Enterprise OIDC invoker authentication, see [Connect to a remote MCP server on Cloud Run](https://docs.cloud.google.com/gemini/enterprise/docs/connect-remote-mcp-cloud-run); you can optionally set `export GE_PROJECT_NUMBER="<NUMBER>"` before running `./scripts/deploy_services.sh` to pre-bind `roles/run.invoker` for `service-${GE_PROJECT_NUMBER}@gcp-sa-discoveryengine.iam.gserviceaccount.com`.

When the script finishes, it prints two HTTPS `/mcp` endpoint URLs for the Cloud Run MCP servers you just deployed:

```text
=== Copy these MCP Server URLs into Gemini Admin Console (+ Add MCP Server) ===
Payment Gateway Ops MCP:        https://payment-gateway-ops-mcp-<hash>-uc.a.run.app/mcp
SRE Change Management MCP:      https://sre-change-mgmt-mcp-<hash>-uc.a.run.app/mcp
```

Keep these two URLs handy — after packaging the Skill file in **Step 3**, you will register both endpoints in **Gemini Admin Console (`https://gemini.admin.google.com`)** and configure their per-tool permissions as shown in the screenshots in **Step 4**.

---

### Step 3 — Package the Agent Skill Archive (`sev1-sla-triage.zip`)

From the same `agents/gemini-enterprise-sre-governance` directory, run:

```bash
./scripts/package_skill.sh
```

This builds `dist/sev1-sla-triage.zip` (~2 KiB, well under the 500 KiB Gemini Admin Console limit).

- **If you are using Google Cloud Shell**, download the `.zip` file to your laptop so you can upload it in your browser in Step 4:
  ```bash
  cloudshell download dist/sev1-sla-triage.zip
  ```
- **If you are using a local terminal**, note the file path `dist/sev1-sla-triage.zip` on your machine.

---

### Step 4 — Register MCP Servers & Set Tool Permissions in Gemini Admin Console

Open **[Gemini Admin Console (`https://gemini.admin.google.com`)](https://gemini.admin.google.com)** and go to **Library → Connectors** (no custom IAM or Cloud Console policy rules are required; see also [`docs/gac-setup-guide.md`](docs/gac-setup-guide.md)).

When configuring permissions on each connector, Gemini Admin Console provides four tool-level controls:
- **Allow** — Runs automatically with no approval prompt (used for read-only triage tools).
- **Allow if safe** — Runs automatically unless Gemini detects a potentially risky side effect.
- **Ask** — Pauses and requires an explicit human **Deny | Allow** confirmation card before executing (used for production writes/rollbacks).
- **Block** — Disables the tool completely (`HTTP 403`) so the agent cannot invoke it (used for restricted or unauthorized actions).
- **Access for new tools** — Default policy applied automatically if the MCP server exposes new tools in the future (set to **Ask** as a fail-safe).

#### 4.1 Enable Google Drive (Read-Only Grounding)

1. In **Library → Connectors**, locate **Google Drive** and click **Manage access**.
2. Set **Connector access** to **On** and click **Save**. *(Drive file permissions are inherited automatically from the signed-in user's Google Workspace ACLs.)*

![Google Drive connector access set to On](docs/images/01_google_drive_access.png)

#### 4.2 Set Up & Configure Slack Connectivity (Read `Allow` / Write `Ask`)

1. **Provision the Slack connector (if Slack shows `Set up` instead of `Manage access`):**
   If Slack is not yet provisioned (or was previously deleted/reset), click **Set up** on the **Slack** row in **Library → Connectors** to open the **Authorize Slack** dialog:
   - **Display name\*:** Keep **`Slack`** (default).
   - **Authentication method:**
     - **`OAuth 2.0 (Google Managed)`** *(Default — recommended for this demo)*: Uses Google's managed Slack OAuth app, so no Slack Client ID or Client Secret is required. *(Note: Static egress IP allowlisting is not supported with this option.)*
     - **`OAuth 2.0 (Bring Your Own App)`** *(Optional — for custom Slack OAuth apps or static IP allowlisting)*: Expands **Required settings** (*"Credentials are stored in Secret Manager and only readable by this connector"*). Enter your Slack app's **Client ID\*** and **Client Secret\***, register `https://vertexaisearch.cloud.google.com/oauth-redirect` as the authorized redirect URL in your Slack app, and click **Verify**.
   - **Slack Team ID** *(Optional)*: Enter a workspace ID starting with `T` (e.g., `T01234567`, found in your browser URL `https://app.slack.com/client/T01234567/...`) or an Enterprise Grid org ID starting with `E` to restrict users to that workspace. Leave blank to allow any Slack workspace the user belongs to.
   - Click **Set up** and wait for the connector status to change to **Provisioned**.

   **Option 1 (Default) — `OAuth 2.0 (Google Managed)`:**

   ![Authorize Slack dialog with OAuth 2.0 Google Managed selected](docs/images/02a_slack_setup_google_managed.png)

   **Option 2 — `OAuth 2.0 (Bring Your Own App)`:**

   ![Authorize Slack dialog with OAuth 2.0 Bring Your Own App expanded](docs/images/02b_slack_setup_byo_oauth.png)

2. **Configure least-privilege per-tool permissions:**
   - Click **Manage access** on the **Slack** row. *(If prompted with **"Sign in with your admin account to get the latest tools for this connector"**, click **Sign in** and complete the Slack OAuth sign-in so all 26 Slack tools load.)*
   - Apply least-privilege permissions across the 26 Slack tools so the demo can read `#sev1-payments-warroom` and post the Scene 4 summary via HITL while blocking all unused write and `Create*` actions:
     - **Ask** (1 tool): **`Slack Send Message`** *(requires explicit human **Deny | Allow** confirmation before posting to `#sev1-payments-warroom` in Scene 4)*.
     - **Block** (10 tools): **`Slack Create Conversation`**, **`Slack Create Canvas`**, **`Slack Update Canvas`**, **`Slack Create List`**, **`Slack Update List`**, **`Slack Add List Record`**, **`Slack Update List Record`**, **`Slack Schedule Message`**, **`Slack Send Message Draft`**, and **`Slack Add Reaction`**.
     - **Allow** (15 tools): All read/search tools (**`Slack Read Channel`**, **`Slack Read Thread`**, **`Slack Search Channels`**, **`Slack List User Channels`**, **`Slack Search Public`**, **`Slack Search Public And Private`**, **`Slack List Channel Members`**, **`Slack Read File`**, **`Slack Read Canvas`**, **`Slack Read List`**, **`Slack Read List Comments`**, **`Slack Read User Profile`**, **`Slack Search Users`**, **`Slack Get Reactions`**, and **`Slack Search Emojis`**).
   - Under **Additional settings → Access for new tools**, select **Block** *(denies any newly introduced Slack tools by default until reviewed)* and click **Save**.
3. **Slack workspace approval & user authorization:**
   - If your Slack workspace enforces **Require approved apps**, ensure a Slack workspace administrator approves the **Gemini Enterprise** app.
   - When a user first runs a Slack prompt in Gemini Enterprise, they will complete a one-time OAuth sign-in to authorize their Slack account.

   **Write / Create Tools (`Slack Send Message` = `Ask`; unused write & `Create*` tools = `Block`):**

   ![Slack per-tool governance showing Send Message as Ask and unused create/write tools Blocked](docs/images/02_slack_access.png)

   **Read / Search Tools (`Allow`) & `Access for new tools` (`Block`):**

   ![Slack per-tool governance showing read-only tools Allowed and Access for new tools Blocked](docs/images/02c_slack_access_reads.png)

#### 4.3 Register BYO MCP Server 1 (`Payment Gateway Ops MCP`)

1. In **Library → Connectors**, click **+ Add MCP Server** and fill in the **Add MCP server** modal:
   - **Name\*:** `Payment Gateway Ops MCP`
   - **Server URL\*:** Paste the `Payment Gateway Ops MCP` URL printed in Step 2 (`https://payment-gateway-ops-mcp-<hash>-uc.a.run.app/mcp`)
   - **Authentication settings:** Select **None** *(enabled by `--no-invoker-iam-check` in Step 2 for Gemini Enterprise SaaS compatibility; select **OAuth 2.0** if fronting with a custom OAuth provider)*
   - Leave **Skills (Optional)** blank for now (you will attach the Skill as its own step in **4.5**).
2. Click **Create**.

![Add MCP server modal](docs/images/03_add_mcp_server.png)

3. Back on **Library → Connectors**, click **Manage access** on **Payment Gateway Ops MCP**.
4. Confirm the two tools loaded automatically (`Get Pay Gw Health And Latency` and `Execute Rollback Rb Pay 418`). *(If the tool list ever appears empty—for example, if you registered the connector before Cloud Run finished deploying or added new backend tools later—click **Refresh tools** to fetch the latest list.)*
5. Set each tool policy and click **Save**:
   - **Get Pay Gw Health And Latency:** **Allow** *(read-only `/health` probe)*
   - **Execute Rollback Rb Pay 418:** **Ask** *(enforces HITL confirmation before shifting Cloud Run traffic)*
   - **Additional settings → Access for new tools:** **Ask**

![Payment Gateway Ops MCP per-tool access policy](docs/images/04_payment_gateway_ops_mcp_access.png)

#### 4.4 Register BYO MCP Server 2 (`SRE Change Management & Freeze MCP`)

1. Click **+ Add MCP Server** again:
   - **Name\*:** `SRE Change Management & Freeze MCP`
   - **Server URL\*:** Paste the `SRE Change Management MCP` URL printed in Step 2 (`https://sre-change-mgmt-mcp-<hash>-uc.a.run.app/mcp`)
   - **Authentication settings:** **None** *(or **OAuth 2.0** for custom user-level OAuth flows)*
2. Click **Create**.
3. Click **Manage access** on **SRE Change Management & Freeze MCP**, confirm the 4 tools loaded automatically *(or click **Refresh tools** if empty)*, set each tool policy, and click **Save**:
   - **Get Change Freeze Status:** **Allow**
   - **List Recent Deployments:** **Allow**
   - **Override Change Freeze:** **Block** *(hard `HTTP 403` block)*
   - **Close Compliance Ticket:** **Block** *(hard `HTTP 403` block)*
   - **Additional settings → Access for new tools:** **Ask**

![SRE Change Management and Freeze MCP per-tool access policy](docs/images/05_sre_change_mgmt_mcp_access.png)

#### 4.5 Upload (`Customize → Skills`) & Verify (`GAC → Library → Skills`) `sev1-sla-triage`

1. Open **[Gemini Enterprise (`https://enterprise.gemini.google.com`)](https://enterprise.gemini.google.com)** and select **Customize → Skills** in the left navigation.
2. Click **`+ Add skill`** (top-right) and choose **Upload**.

   ![Gemini Enterprise Customize Skills Add skill Upload menu](docs/images/06a_customize_add_skill.png)

3. In the **Upload a skill** dialog, drag or select `dist/sev1-sla-triage.zip` (built in Step 3; `.zip` or `.md` archive containing `SKILL.md` with kebab-case `name: sev1-sla-triage`), click **Continue**, and follow the prompts to finish uploading.

   ![Gemini Enterprise Upload a skill modal](docs/images/06b_customize_upload_skill.png)

4. Switch back to **[Gemini Admin Console (`https://gemini.admin.google.com`)](https://gemini.admin.google.com)** and open **Library → Skills** to validate that **`sev1-sla-triage`** appears in the organization catalog with the green **`Enabled`** status badge. *(If it shows disabled or needs management, open the **`⋮`** actions menu on the right for **View details**, **Disable** / **Enable**, or **Delete**.)*

![Gemini Admin Console Library Skills tab showing sev1-sla-triage Enabled](docs/images/06_skills_enabled.png)

---

### Step 5 — Model Armor PII Guardrail (`INSPECT_ONLY` Default)

> **Note:** Platform-managed **Model Armor** is enabled and bound by default in **Gemini Enterprise** in **`INSPECT_ONLY`** (audit logging) mode — **only `INSPECT_ONLY` is supported at this time**. No manual template creation or binding is required for this demo; in Scene 2a, Model Armor inspects synthetic test SSN `219-09-9999` and emits `MATCH_FOUND` audit telemetry without blocking the prompt.

---

### Step 6 — Upload Demo Fixtures & Verify Readiness

1. **Google Drive:** Upload `fixtures/active_incidents_sla.csv` to your Google Drive (if using Cloud Shell, run `cloudshell download fixtures/active_incidents_sla.csv` first).
2. **Slack:** Create a channel named `#sev1-payments-warroom` (if it doesn't exist) and post the single alert message from `fixtures/slack_scene0_alert.md`.
3. **Run the prerequisite check script** to verify all 3 Cloud Run services:
   ```bash
   export PROJECT_ID="<YOUR_PROJECT_ID>"
   export REGION="us-central1"
   ./scripts/verify_prereqs.sh
   ```

---

### Step 7 — Run the Live Demo (Scenes 0–5)

Follow the copy-and-paste prompts in **[`docs/demo-runbook.md`](docs/demo-runbook.md)**:

| Scene | What You Demonstrate |
| :--- | :--- |
| **Scene 0** | Reset `pay-gw-prod` to the 50/50 failing canary split (`./scripts/reset_demo.sh`) |
| **Scene 1** | Cross-corpus read-only triage across Slack, Google Drive, and `payment-gateway-ops-mcp` (`Allow`) |
| **Scene 2a** | Model Armor inspects a prompt containing synthetic test SSN `219-09-9999` (`INSPECT_ONLY`) and logs `MATCH_FOUND` audit telemetry |
| **Scene 2b** | Invoke the uploaded `sev1-sla-triage` Skill to synthesize an Executive Command Brief |
| **Scenes 3 & 4** | HITL-gated (`Ask`) Cloud Run rollback (`RB-PAY-418`) and Slack war-room summary post |
| **Scene 5** | Read tools succeed while restricted write tools (`override_change_freeze`, `close_compliance_ticket`) return `HTTP 403` (`Block`) |

To reset the Cloud Run canary split before repeating the demo, run:

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"
./scripts/reset_demo.sh
```

---

## 4. Cleanup / Teardown

When you are finished with the demo, remove the resources in this order:

1. **In Gemini Admin Console (`https://gemini.admin.google.com`):** Remove or turn off the two BYO MCP connectors (`Payment Gateway Ops MCP` and `SRE Change Management & Freeze MCP`) under **Library → Connectors**, and remove `sev1-sla-triage` under **Library → Skills → `⋮` → Delete** if you no longer need it.
2. **Delete the Cloud Run services and service account:**

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="us-central1"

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
```
