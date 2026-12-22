# Building AI Agents 3 Ways for Production with Google Cloud

Companion starter repository for the Google Cloud codelab **[Building AI Agents 3 Ways for Production with Google Cloud](https://codelabs.developers.google.com/build-ai-agents-3-ways-prod)**.

Move **Cymbal Shop** from prototype to production across three governed paths unified by **Agent Registry**:

* **Way 1 — Developer Path:** Private Cloud Run MCP server (`--no-allow-unauthenticated`) + custom Python ADK agent deployed to **Agent Runtime** with **Agent Identity**, **Model Armor**, and **Cloud Trace**.
* **Way 2 — Data Warehouse Path:** **BigQuery Data Agent** with **Row-Level Security**, masked **Authorized Views**, a **Verified Query**, and a query cost cap.
* **Way 3 — Low-Code Platform Path:** **Gemini Enterprise Workflow Builder** *(requires a verified Google Workspace or Cloud Identity domain)* orchestrating Way 1, Way 2, a Cloud Storage Return Policy PDF, and a fail-closed **Human-in-the-Loop Approval** gate.

## Quick Start (Cloud Shell)

Use a sparse checkout to download only this codelab folder:

```bash
cd "$HOME"
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/GoogleCloudPlatform/devrel-demos.git devrel-demos
cd devrel-demos
git sparse-checkout set codelabs/build-ai-agents-3-ways-prod
cd codelabs/build-ai-agents-3-ways-prod
```

## Guided 1-Line Commands

| Command | What It Does |
|---|---|
| `./scripts/bootstrap.sh` | Enables APIs and sets up BigQuery data + Row-Level Security + Authorized Views, Return Policy PDF, and Model Armor. |
| `./scripts/1_deploy_tool.sh` | Deploys the private Cloud Run MCP refund tool, proves public traffic gets `403`, and registers it in **Agent Registry**. |
| `./scripts/2_deploy_agent.sh` | Deploys the Python ADK Refund Agent to **Agent Runtime** with its own **Agent Identity** and least-privilege access. |
| `./scripts/3_test_agent.sh` | Runs a live order lookup and a live $5,000 fake-refund jailbreak blocked by **Model Armor**. |
| `./scripts/cleanup.sh` | Deletes all workshop resources to keep cost under $5 USD. |

## License

Apache 2.0 — see the repository root [`LICENSE`](../../LICENSE) for details.
