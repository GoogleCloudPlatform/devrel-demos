# The Vibe-to-Live Launch-Gate Checklist

Keep vibecoding the prototype. Engineer the boundaries before real users show up.

Use this prioritized 3x2 matrix to check both **classic app guardrails** and **new AI agent guardrails** before you share the link, onboard real users, or scale.

| Launch Gate | Classic App Guardrails | AI Agent Guardrails |
| :--- | :--- | :--- |
| **P0 - Don't share the link yet** | - Keep all API keys and secrets server-side (e.g., Secret Manager) - never in frontend JS or Git<br>- Require authentication on every backend route<br>- Never return raw `SELECT *` table rows (drop Personally Identifiable Information (PII)) | - Require authentication on every Model Context Protocol (MCP) server and tool endpoint<br>- Set hard `max_steps`, token ceilings, and billing/quota caps<br>- Never rely on a system prompt alone to guard money, pricing, or privileges |
| **P1 - Before real users rely on it** | - Use least-privilege database/Identity and Access Management (IAM) roles + Row-Level Security (RLS)<br>- Derive user identity from verified server tokens, not request params<br>- Add deterministic unit tests and graceful error handling | - Move business and approval rules into deterministic backend code<br>- Use an out-of-band Human-in-the-Loop (HITL) approval state machine (`PENDING_APPROVAL`) for high-stakes actions<br>- Enforce strict tool schemas and idempotency keys on every write<br>- Turn on OpenTelemetry (OTel) tracing (e.g., Cloud Trace) to debug every LLM + tool step |
| **P2 - Before you iterate & scale** | - Add per-user rate limits on expensive routes<br>- Enforce query `LIMIT`, partition filters, and byte caps (e.g., BigQuery `maximum_bytes_billed`) | - Run a tiny golden eval suite (15-30 cases, including adversarial regressions) in your deploy pipeline before prompt or model updates<br>- Screen user prompts and untrusted MCP tool outputs outside the model (e.g., Model Armor) |

## Quick 5-Minute Pre-Flight Audit

Before pasting your prototype link in Slack, LinkedIn, or a conference chat:

1. **Open DevTools -> Sources / Network:** Search for `AIza`, `sk-`, `whsec_`, `service_role`, or secret tokens.
2. **Test unauthenticated access:** Hit your `/api/*` and `/mcp` endpoints in an incognito window or `curl` without credentials.
3. **Test cross-user IDs:** Swap your user/ticket ID for another ID (`1041` -> `1042`). Does the server reject it?
4. **Try talking your agent into breaking a rule:** Ask it to waive a fee, refund twice, or print another user's record.
5. **Check your cloud spend guardrails:** Confirm billing alerts, hard quotas, `max_steps`, and query caps are active.
