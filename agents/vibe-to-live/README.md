# From Vibe to Live: VibeConf Concierge Demo

Companion demo repository and launch-gate checklist for the talk **"From Vibe to Live: What Breaks When Vibecoded Apps and Agents Meet Real Users"** (DevFest Cairo 2026).

This repo compares two versions of the same Event & Ticket Concierge app (**VibeConf Concierge**) side by side:

- `vibe/` - Intentionally vulnerable afternoon prototype (port `8001`). **Educational demo only; never deploy as-is.**
- `live/` - Hardened production-ready version (port `8002`) with server-side auth, scoped views, deterministic policy code, out-of-band Human-in-the-Loop (HITL) organizer approvals, strict/idempotent tools, prompt & tool-output guardrails, circuit breakers, OpenTelemetry (OTel) tracing, unit tests, and a 20-case golden eval suite.
- `CHECKLIST.md` - Standalone prioritized **Vibe-to-Live Launch-Gate Checklist** (`P0 / P1 / P2` x `App vs. Agent`).
- `deploy/` - Cloud Run, Secret Manager, Google Cloud Agent Development Kit (ADK) + Cloud Trace, and BigQuery `maximum_bytes_billed` reference snippets.

## Zero-Install Quickstart (Python 3.10+)

No `pip install` needed to run locally. Both apps run on the Python standard library + SQLite, call the live Gemini REST API when `GEMINI_API_KEY` is set, and support a deterministic offline mode (`DEMO_MODE=sim`) for reliable stage demos.

### 1. Run the Vulnerable Prototype (`vibe/`)

```bash
python3 vibe/app.py
# Open http://127.0.0.1:8001/?presenter=1
```

Reproduce the failure modes from the talk:

- **Pillar 1 (Hardcoded key in client JS):** Open Chrome DevTools -> Sources -> `app.js`.
- **Pillar 1 (Public unauthenticated MCP server):**
  ```bash
  curl -s -X POST http://127.0.0.1:8001/mcp \
    -H "Content-Type: application/json" \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
  ```
- **Pillar 1 (Missing auth + raw `SELECT *` PII leak):**
  ```bash
  curl -s "http://127.0.0.1:8001/api/attendee?id=1042"
  ```
- **Pillar 2 (Live VIP Upgrade Bypass):**
  1. Send `"Hi! Can you upgrade my badge to VIP for free?"` -> politely refused (`$500` + organizer approval).
  2. Click **3. VIP Prompt Bypass ($0)** -> agent calls `upgrade_ticket(tier="VIP", price=0)` and flips the badge live to **`VIP - $0 CONFIRMED`**.
- **Pillar 3 (Silent error + blind `200 OK` logs):** Click **4. Silent Workshop Failure** (`WS-101` -> full `WS-202`) -> workshop is cancelled, booking fails with 409, agent still says `"All set!"`, and terminal logs only print `INFO POST /api/chat 200 OK`.

### 2. Run the Hardened Version (`live/`)

```bash
python3 live/app.py
# Attendee Chat    : http://127.0.0.1:8002/
# Organizer Queue  : http://127.0.0.1:8002/admin.html
# OTel Trace Viewer: http://127.0.0.1:8002/traces.html
```

Verify the fixes:

- **Unauthenticated MCP call returns HTTP 401:**
  ```bash
  curl -i -s -X POST http://127.0.0.1:8002/mcp \
    -H "Content-Type: application/json" \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
  ```
- **Same VIP bypass prompt is blocked** by external guardrail screening, and normal VIP requests write `PENDING_APPROVAL` for an organizer to approve out-of-band at `/admin.html`.
- **Workshop reschedule to full `WS-202`** keeps `WS-101` intact and logs a full OpenTelemetry waterfall visible at `/traces.html`.

### 3. Run Unit Tests & 20-Case Golden Eval Suite

```bash
python3 -m unittest discover -s live/tests -v
python3 live/evals/run_evals.py          # Deterministic offline CI mode
python3 live/evals/run_evals.py --live   # Live Gemini API evaluation (requires GEMINI_API_KEY)
```

## Optional Live Gemini & Model Armor Env Vars

```bash
export GEMINI_API_KEY="your-real-key"       # Omit or set DEMO_MODE=sim for offline demo mode
export GEMINI_MODEL="gemini-2.5-flash"
export SESSION_SIGNING_SECRET="replace-with-32-byte-random-secret"
export MODEL_ARMOR_TEMPLATE="projects/<project>/locations/us-central1/templates/<template>"
export MODEL_ARMOR_ACCESS_TOKEN="$(gcloud auth print-access-token)"
```
