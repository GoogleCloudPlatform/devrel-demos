

# Enterprise Support Agent Blueprint (Low-Latency RAG)

This repository provides a reference architecture for an event-driven, low-latency Enterprise Support Agent. It demonstrates how to decouple monolithic RAG pipelines into five modular subtasks using the Google Agent Development Kit (ADK), Cloud SQL for PostgreSQL (`pgvector` + `google_ml_integration`), Agent Runtime on Gemini Enterprise Agent Platform, and Model Armor.

**For the full, step-by-step walkthrough, refer to the [Google Cloud tutorial](https://cloud.google.com/gemini-enterprise-agent-platform/tutorials/deploy-low-latency-support-agent).**

## Architecture & Subtasks

1. **Ingestion & Governance (`subtask1_ingestion/`):** Cloud Run (FastAPI) endpoint that validates mandatory YAML frontmatter (`Target_Audience`, `Last_Verified_Date` within 540 days, `Content_Owner`), rejects unsupported wiki macros, and forwards validated Markdown over authenticated HTTPS (ID token).
2. **AST Chunking (`subtask2_chunking_embedding/`):** Cloud Run (FastAPI) worker that parses Markdown structurally with `mistune`, splits strictly on heading boundaries (`#`, `##`, `###`), attaches ancestor heading breadcrumbs (`hierarchy`), and passes chunks to the vector store client.
3. **In-Database Embeddings & Vector Store (`subtask3_vector_store/` + `infra/schema.sql`):** Cloud SQL for PostgreSQL 18 (`pgvector` + `google_ml_integration`) generates 3,072-dimension embeddings natively in SQL (`gemini-embedding-001` via `google_ml.embedding()`), commits normalized chunks into an HNSW `halfvec(3072)` index (`halfvec_cosine_ops`), and enforces Attribute-Based Access Control (ABAC) via a SQL CTE and `JOIN` on `kb_documents`.
4. **ADK Agent & Deterministic Tools (`subtask4_agent_runtime/`):** ADK agent (`gemini-3.8-flash` routed to the `global` endpoint via `client_kwargs`) deployed to Agent Runtime on Gemini Enterprise Agent Platform. Screens inbound prompts via a Model Armor `before_model_callback`, enforces a `0.65` similarity threshold in code, and invokes Pydantic-typed tool schemas (`EnterpriseWikiSearchRequest`, `ITSMTicketRequest`, `OutcomeRecordRequest`).
5. **Closed-Loop Telemetry & Gap Detection (`subtask5_closed_loop_eval/`):** Streams turn outcomes via Pub/Sub into BigQuery (`agent_telemetry.turn_events`) and uses `GapClusteringService` (`gemini-3.8-flash`) to draft pre-structured Markdown runbooks from `no_coverage` query clusters for `Content_Owner` review.

## Enterprise Security & Governance

1. **Session-Scoped Caller Context (`ToolContext`):** Tools read `user_audience` (defaulting to least-privilege `All-Employees`), `user_id`, and `session.id` from ADK `ToolContext` session state rather than accepting caller identity from the LLM. For production deployments with sensitive secrets, pair this with an isolated **Agent Identity** (or custom service account), **Cloud SQL IAM database authentication** (`cloudsql.iam_authentication = "on"`), and On-Behalf-Of (OBO) credentials.
2. **Deterministic Routing:** LLMs synthesize grounded answers and draft runbooks, while operational actions (ITSM ticket creation, outcome logging) execute via deterministic, typed tool functions.
3. **Model Armor Prompt Defense:** Inbound user prompts are pre-screened before each model call for prompt injection, jailbreak attempts, and malicious URLs. *(Create a template named `default-safety-template` using `gcloud model-armor templates create` before deploying).*

### Networking Notes

* **Cloud SQL Private Service Connect (PSC):** `infra/main.tf` disables public IP access (`ipv4_enabled = false`), enables PSC on `kb-lowlatency-store` (`psc_config`), and creates a private PSC endpoint (`kb-sql-psc-endpoint`) on the `default` VPC network.
* **Cloud Run Direct VPC Egress:** `kb-chunk-embed-service` connects to Cloud SQL's PSC endpoint IP over Direct VPC egress (`--vpc-egress=private-ranges-only`).
* **Agent Runtime PSC Interface (PSC-I) & DNS Peering:** When deployed to Agent Runtime with a PSC interface (`kb-agent-attachment`), configure DNS peering (`dns_peering_configs`) to private Cloud DNS zones backed by a global PSC endpoint for Google APIs (`googleapis.com.`) and a regional PSC endpoint for Model Armor (`modelarmor.<REGION>.rep.googleapis.com.`), avoiding Cloud NAT or a self-managed egress proxy VM.
* **Local Development Only:** For quick local testing against Cloud SQL outside the VPC, temporarily enable `ipv4_enabled = true` in `infra/main.tf` and connect via the Cloud SQL Auth Proxy (or run `cloud-sql-proxy --psc` from inside a VPC-connected host with PSC DNS configured).

## Quickstart

Clone only this sample directory and provision the infrastructure:

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/GoogleCloudPlatform/devrel-demos.git
cd devrel-demos
git sparse-checkout set ai-ml/enterprise-support-adk-pgvector
cd ai-ml/enterprise-support-adk-pgvector

export PROJECT_ID=<YOUR_PROJECT_ID>
export REGION=us-central1

# Initialize and apply Terraform
cd infra
terraform init
terraform plan -out=tfplan -var="project_id=<span class="katex"><span class="katex-html" aria-hidden="true"><span class="katex-base"><span class="katex-strut" style="height:0.8444em;vertical-align:-0.15em;"></span><span class="mord"><span class="mord mathnormal" style="margin-right:0.1389em;">P</span><span class="mord mathnormal" style="margin-right:0.0077em;">R</span><span class="mord mathnormal" style="margin-right:0.0278em;">O</span><span class="mord mathnormal" style="margin-right:0.0962em;">J</span><span class="mord mathnormal" style="margin-right:0.0576em;">E</span><span class="mord mathnormal" style="margin-right:0.0715em;">C</span><span class="mord"><span class="mord mathnormal" style="margin-right:0.1389em;">T</span><span class="msupsub"><span class="vlist-t vlist-t2"><span class="vlist-r"><span class="vlist" style="height:0.3283em;"><span style="top:-2.55em;margin-left:-0.1389em;margin-right:0.05em;"><span class="pstrut" style="height:2.7em;"></span><span class="katex-sizing reset-size6 size3 mtight"><span class="mord mathnormal mtight" style="margin-right:0.0785em;">I</span></span></span></span><span class="vlist-s">​</span></span><span class="vlist-r"><span class="vlist" style="height:0.15em;"><span></span></span></span></span></span></span><span class="mord mathnormal" style="margin-right:0.0278em;">D</span></span><span class="mord">&quot;</span><span class="mspace" style="margin-right:0.2222em;"></span><span class="mbin">−</span><span class="mspace" style="margin-right:0.2222em;"></span></span><span class="katex-base"><span class="katex-strut" style="height:0.4306em;"></span><span class="mord mathnormal" style="margin-right:0.0359em;">v</span><span class="mord mathnormal">a</span><span class="mord mathnormal" style="margin-right:0.0278em;">r</span><span class="mspace" style="margin-right:0.2778em;"></span><span class="mrel">=</span><span class="mspace" style="margin-right:0.2778em;"></span></span><span class="katex-base"><span class="katex-strut" style="height:0.8889em;vertical-align:-0.1944em;"></span><span class="mord">&quot;</span><span class="mord mathnormal" style="margin-right:0.0278em;">r</span><span class="mord mathnormal">e</span><span class="mord mathnormal" style="margin-right:0.0359em;">g</span><span class="mord mathnormal">i</span><span class="mord mathnormal">o</span><span class="mord mathnormal">n</span><span class="mspace" style="margin-right:0.2778em;"></span><span class="mrel">=</span></span></span></span>{REGION}"
terraform apply tfplan
```

Once infrastructure is provisioned, see the [Google Cloud tutorial](https://cloud.google.com/gemini-enterprise-agent-platform/tutorials/deploy-low-latency-support-agent) for database/Secret Manager setup, schema import (`gcloud sql import sql`), Cloud Run deployment, Model Armor configuration, hardened PSC/egress networking, and Agent Runtime deployment steps.
