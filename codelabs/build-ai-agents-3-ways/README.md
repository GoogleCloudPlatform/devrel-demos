# Cymbal Shop: Build AI Agents 3 Ways with Google Cloud

Companion starter repository for the hands-on workshop **Build AI Agents 3 Ways with Google Cloud**.

* **Way 1 (Code-First - ADK + BigQuery MCP):** Complete the `# TODO` blocks in `cymbal_refund_agent/agent.py` to connect Google's managed BigQuery remote MCP server (`https://bigquery.googleapis.com/mcp`) for read-only order lookups, add a policy-checked Python refund tool that writes to `cymbal_shop.refunds`, test it visually in **ADK Web**, and optionally deploy to **agent runtime**.
* **Way 2 (Data-First - BigQuery Data Agents):** Build `Cymbal Analytics Agent` directly inside BigQuery to ask plain-English questions, run SQL, and plot charts.
* **Way 3 (Low-Code - workflow builder in Gemini):** Connect your Way 1 and Way 2 agents with Cymbal Shop's Return Policy PDF and a **Human Manager Approval** pause. *(Requires a verified Google Workspace or Cloud Identity domain account; personal `@gmail.com` attendees follow the instructor's live walkthrough.)*

## Folder layout

```text
build-ai-agents-3-ways/
├── cymbal_refund_agent/
│   ├── __init__.py            # Package marker for ADK discovery
│   ├── db.py                  # Pre-built MCP OAuth header & BigQuery refund helpers
│   ├── agent.py               # Starter agent with TODO 1, TODO 2, and TODO 3
│   └── requirements.txt       # Dependencies for optional agent runtime deploy
├── data/
│   ├── orders.csv             # 20 Cymbal Shop retail orders
│   ├── customers.csv          # 10 Cymbal Shop customers
│   └── docs/
│       └── cymbal_return_policy.pdf
├── scripts/
│   ├── bootstrap.sh           # Enables APIs, grants MCP/BQ roles, loads tables & uploads policy PDF
│   └── cleanup.sh             # Deletes BigQuery dataset, policy bucket & local env files
└── solution/
    └── cymbal_refund_agent/
        └── agent.py           # Completed Way 1 reference solution
```

## Quick start (Cloud Shell)

```bash
chmod +x scripts/*.sh
./scripts/bootstrap.sh
```
