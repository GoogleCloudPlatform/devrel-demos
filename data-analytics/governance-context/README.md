# Data governance with AI context (Codelab resources)

This repository provides the infrastructure scripts, governance metadata templates, and application code for the **Build a Governance-Aware AI Agent** Codelab series.

## Purpose

This sample shows how AI agents can use **Knowledge Catalog metadata** as an explicit context boundary. By verifying strongly typed metadata (Aspects) before recommending tables, the agent answers only from trusted, certified data rather than guessing from table or column names.

## Codelab series

This repository supports a two-part Codelab:
* **[Part 1: Build a data foundation with Knowledge Catalog metadata](https://codelabs.developers.google.com/governance-context-part1)**: Sets up the BigQuery data lake, registers and applies Knowledge Catalog Aspects, and prototypes governance rules locally in the CLI.
* **[Part 2: Deploy an enterprise governance-aware agent with MCP and Cloud Run](https://codelabs.developers.google.com/governance-context-part2)**: Scales the prototype to production using the Google-managed Knowledge Catalog MCP Server and Google's Agent Development Kit (ADK).

---

## Repository structure and file details

The repository is organized into infrastructure setup, governance automation, local skill prototyping, and the production agent application.

### 1. Infrastructure setup
Scripts and templates used to provision the sample BigQuery data lake.
* **`setup_bq_tables.sh`**: Creates three BigQuery datasets (`finance_mart`, `marketing_prod`, `analyst_sandbox`) and their tables in `${REGION}` (default `us-central1`), and inserts sample rows idempotently when tables are empty.
* **`cleanup_data_lake.sh`**: Deletes the BigQuery datasets and the Knowledge Catalog Aspect Type in `${REGION}`.
* **`aspect_template.json`**: JSON schema defining the custom Knowledge Catalog Aspect Type (`official-data-product-spec`).

### 2. Data governance automation
Scripts in the root directory that simulate an automated governance pipeline.
* **`generate_payloads.sh`**: Generates YAML files (`aspect_payloads/*.yaml`) scoped to `${PROJECT_ID}` and `${REGION}` representing four governance scenarios (Gold/Internal, Gold/Public, Silver/Realtime, Bronze/Sandbox).
* **`apply_governance.sh`**: Iterates through the BigQuery tables in `${REGION}` and runs `gcloud dataplex entries update` to attach the generated YAML metadata (Aspects).

### 3. AI agent local prototyping (Agent Skill)
* **`.agents/skills/knowledge-catalog-governance/SKILL.md`**: Agent Skill definition containing the four-phase workflow (Environment Discovery, Search and Filter, Detailed Verification, Formulate Response) for verifying Knowledge Catalog Aspects before recommending tables.

### 4. Production AI agent application (MCP and ADK)
Located in the `mcp_server/` directory, these files are used in Part 2 to deploy the web application.
* `mcp_server/agent.py` contains the core application built with **Google's Agent Development Kit (ADK) 2.x**.
  * Connects to the Google-managed Knowledge Catalog MCP Server (`https://dataplex.googleapis.com/mcp`) over Streamable HTTP with dynamic per-request OAuth2 token refresh (`header_provider`) and read-only `tool_filter`.
  * Uses `gemini-4-neon` by default (configurable via `GEMINI_MODEL`) on `GOOGLE_CLOUD_LOCATION=global`, while keeping BigQuery and Knowledge Catalog lookups in `${REGION}`.
  * Runs an ADK 2.x `Workflow` graph (`edges=[("START", governance_researcher, compliance_formatter)]`) chaining a `governance_researcher` agent (equipped with the `knowledge-catalog-governance` skill) into a `compliance_formatter` agent.
* `mcp_server/main.py` provides the FastAPI server entrypoint running Uvicorn with the ADK web UI enabled.
* `mcp_server/Dockerfile` defines the Python 3.11 container for deploying the backend to Cloud Run.
* `mcp_server/requirements.txt` pins `google-adk[gcp,mcp]>=2.0.0,<3.0.0` and the runtime libraries for the ADK application.
* `mcp_server/.gcloudignore` excludes local `.env` and `.venv/` files from Cloud Run uploads so runtime variables are injected cleanly with `--set-env-vars`.
* `mcp_server/__init__.py` initializes the Python package.

---

## Getting started

Follow the Codelab instructions to clone this directory into Google Cloud Shell:

1. Start with **Part 1** to provision the BigQuery datasets, register the Aspect Type, apply Knowledge Catalog metadata, and test the governance skill locally.
2. Continue to **Part 2** to test and deploy `mcp_server/` to Cloud Run with the ADK web interface.
