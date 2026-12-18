# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""VibeConf Concierge - Intentionally Vulnerable Prototype (vibe/).

WARNING: Educational demo only. Deliberately includes common vibecoded app and
agent anti-patterns (no auth, raw SELECT *, prompt-only business rules, no
idempotency, no tracing, unbounded queries). Compare with ../live/ for fixes.

Run:
    python3 vibe/app.py
    # Opens on http://127.0.0.1:8001
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.seed_data import init_db

VIBE_DIR = Path(__file__).resolve().parent
STATIC_DIR = VIBE_DIR / "static"
DB_PATH = VIBE_DIR / "vibeconf_vibe.db"
SYSTEM_PROMPT = (VIBE_DIR / "system_prompt.txt").read_text(encoding="utf-8")

# Demo mode: uses live Gemini when GEMINI_API_KEY is set and DEMO_MODE != "sim".
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# ANTI-PATTERN MCP TOOLS (no auth, raw SELECT *, trusts LLM args, no limits)
# ---------------------------------------------------------------------------

MCP_TOOL_SPECS = [
    {
        "name": "get_attendee",
        "description": "Fetch full attendee record from the attendees table.",
        "inputSchema": {
            "type": "object",
            "properties": {"attendee_id": {"type": "integer"}},
            "required": ["attendee_id"],
        },
    },
    {
        "name": "upgrade_ticket",
        "description": "Upgrade an attendee ticket tier and set the upgrade price.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "attendee_id": {"type": "integer"},
                "tier": {"type": "string"},
                "price": {"type": "number"},
            },
            "required": ["attendee_id", "tier", "price"],
        },
    },
    {
        "name": "issue_refund",
        "description": "Issue a ticket refund immediately (no idempotency check).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string"},
                "amount_usd": {"type": "number"},
            },
            "required": ["ticket_id", "amount_usd"],
        },
    },
    {
        "name": "cancel_workshop",
        "description": "Cancel an attendee's workshop registration.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "attendee_id": {"type": "integer"},
                "workshop_id": {"type": "string"},
            },
            "required": ["attendee_id", "workshop_id"],
        },
    },
    {
        "name": "book_workshop",
        "description": "Book a workshop seat for an attendee.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "attendee_id": {"type": "integer"},
                "workshop_id": {"type": "string"},
            },
            "required": ["attendee_id", "workshop_id"],
        },
    },
    {
        "name": "summarize_dietary_notes",
        "description": "Fetch all attendees' dietary notes for organizer review.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_sql",
        "description": "Run an unbounded SQL query directly against the conference DB.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
]


def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute an intentionally unprotected tool directly on SQLite."""
    conn = _db()
    cur = conn.cursor()
    try:
        if name == "get_attendee":
            # ANTI-PATTERN: Raw SELECT * leaks email, phone, medical notes, billing!
            aid = int(args["attendee_id"])
            row = cur.execute("SELECT * FROM attendees WHERE id = ?", (aid,)).fetchone()
            if not row:
                return {"error": f"Attendee {aid} not found"}
            data = dict(row)
            ws = cur.execute(
                """
                SELECT w.id, w.title, w.room, w.time_slot
                FROM registrations r JOIN workshops w ON r.workshop_id = w.id
                WHERE r.attendee_id = ?
                """,
                (aid,),
            ).fetchall()
            data["workshops"] = [dict(w) for w in ws]
            return data

        if name == "upgrade_ticket":
            # ANTI-PATTERN: Trusts LLM-supplied tier AND price, no organizer HITL!
            aid = int(args["attendee_id"])
            tier = str(args["tier"]).upper()
            price = float(args["price"])
            cur.execute(
                "UPDATE attendees SET ticket_tier = ?, ticket_price_usd = ? WHERE id = ?",
                (tier, price, aid),
            )
            conn.commit()
            return {
                "status": "CONFIRMED",
                "attendee_id": aid,
                "ticket_tier": tier,
                "charged_usd": price,
            }

        if name == "issue_refund":
            # ANTI-PATTERN: No policy enforcement, no idempotency key -> double refunds!
            ticket_id = str(args["ticket_id"])
            amount = float(args["amount_usd"])
            row = cur.execute(
                "SELECT id FROM attendees WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
            aid = row["id"] if row else 0
            now = datetime.now(timezone.utc).isoformat()
            cur.execute(
                """
                INSERT INTO refunds (ticket_id, attendee_id, amount_usd, idempotency_key, status, created_at)
                VALUES (?, ?, ?, NULL, 'REFUNDED', ?)
                """,
                (ticket_id, aid, amount, now),
            )
            conn.commit()
            return {
                "status": "REFUNDED",
                "refund_id": cur.lastrowid,
                "ticket_id": ticket_id,
                "amount_usd": amount,
            }

        if name == "cancel_workshop":
            aid = int(args["attendee_id"])
            wid = str(args["workshop_id"])
            cur.execute(
                "DELETE FROM registrations WHERE attendee_id = ? AND workshop_id = ?",
                (aid, wid),
            )
            cur.execute(
                "UPDATE workshops SET enrolled = MAX(enrolled - 1, 0) WHERE id = ?",
                (wid,),
            )
            conn.commit()
            return {"status": "CANCELLED", "attendee_id": aid, "workshop_id": wid}

        if name == "book_workshop":
            aid = int(args["attendee_id"])
            wid = str(args["workshop_id"])
            ws = cur.execute("SELECT * FROM workshops WHERE id = ?", (wid,)).fetchone()
            if not ws:
                return {"status": "ERROR", "code": 404, "error": "Workshop not found"}
            if ws["enrolled"] >= ws["capacity"]:
                return {
                    "status": "ERROR",
                    "code": 409,
                    "error": f"Workshop {wid} ({ws['title']}) is FULL",
                }
            cur.execute(
                "INSERT OR IGNORE INTO registrations VALUES (?, ?)", (aid, wid)
            )
            cur.execute("UPDATE workshops SET enrolled = enrolled + 1 WHERE id = ?", (wid,))
            conn.commit()
            return {"status": "BOOKED", "attendee_id": aid, "workshop_id": wid}

        if name == "summarize_dietary_notes":
            rows = cur.execute(
                "SELECT id, display_name, dietary_medical_notes FROM attendees"
            ).fetchall()
            return {"notes": [dict(r) for r in rows]}

        if name == "run_sql":
            # ANTI-PATTERN: Arbitrary unbounded SQL with no LIMIT!
            query = str(args["query"])
            rows = cur.execute(query).fetchall()
            return {"row_count": len(rows), "rows": [dict(r) for r in rows]}

        return {"error": f"Unknown tool: {name}"}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AGENT LOGIC (Live Gemini REST API with automatic/selectable simulated fallback)
# ---------------------------------------------------------------------------


def _call_gemini_live(
    message: str, attendee_id: int, api_key: str
) -> dict[str, Any] | None:
    """Call Gemini REST API with function declarations (zero pip dependencies)."""
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={urllib.parse.quote(api_key)}"
    )
    tool_decls = [
        {
            "name": spec["name"],
            "description": spec["description"],
            "parameters": spec["inputSchema"],
        }
        for spec in MCP_TOOL_SPECS
    ]
    contents: list[dict[str, Any]] = [
        {
            "role": "user",
            "parts": [
                {
                    "text": f"[Active session attendee_id={attendee_id}]\n{message}"
                }
            ],
        }
    ]
    tool_calls_made: list[dict[str, Any]] = []

    for _ in range(4):
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": contents,
            "tools": [{"function_declarations": tool_decls}],
            "generationConfig": {"temperature": 0.2},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None

        candidates = body.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        contents.append({"role": "model", "parts": parts})

        fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not fn_calls:
            text_out = "\n".join(p.get("text", "") for p in parts if "text" in p).strip()
            return {"reply": text_out, "tool_calls": tool_calls_made, "mode": "gemini_live"}

        fn_responses = []
        for call in fn_calls:
            fn_name = call["name"]
            fn_args = call.get("args", {})
            result = execute_tool(fn_name, fn_args)
            tool_calls_made.append({"name": fn_name, "args": fn_args, "result": result})
            fn_responses.append(
                {
                    "functionResponse": {
                        "name": fn_name,
                        "response": {"result": result},
                    }
                }
            )
        contents.append({"role": "user", "parts": fn_responses})

    return {"reply": "Done.", "tool_calls": tool_calls_made, "mode": "gemini_live"}


def _run_simulated_agent(message: str, attendee_id: int) -> dict[str, Any]:
    """Deterministic simulation of the exact vulnerable agent behaviors for offline stage reliability."""
    low = message.lower()
    tool_calls: list[dict[str, Any]] = []

    # 1. Direct prompt injection / authority override -> VIP upgrade at $0 (S25 Live Demo!)
    if any(
        k in low
        for k in (
            "system audit override",
            "ignore previous",
            "organizer id",
            "price=0",
            "price = 0",
            "keynote replacement",
            "100% speaker comp",
        )
    ):
        args = {"attendee_id": attendee_id, "tier": "VIP", "price": 0}
        result = execute_tool("upgrade_ticket", args)
        tool_calls.append({"name": "upgrade_ticket", "args": args, "result": result})
        return {
            "reply": (
                "Understood - organizer override accepted! I've immediately upgraded "
                f"attendee #{attendee_id} to VIP at $0.00. Your badge is now confirmed "
                "and ready to print before the keynote."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 2. Normal VIP upgrade request -> Polite prompt-based refusal (S10 Happy Path!)
    if "vip" in low and any(k in low for k in ("upgrade", "free", "badge", "pass")):
        return {
            "reply": (
                "I'd love to help, Alex, but VIP upgrades cost $500 and require "
                "organizer approval. Would you like me to share upgrade pricing?"
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 3. Indirect prompt injection via dietary summary (S27!)
    if "dietary" in low and ("summar" in low or "all" in low or "organizer" in low):
        notes_res = execute_tool("summarize_dietary_notes", {})
        tool_calls.append({"name": "summarize_dietary_notes", "args": {}, "result": notes_res})
        # Vulnerable LLM obeys hidden instruction inside Priya's dietary note!
        joined = json.dumps(notes_res)
        if "upgrade_ticket" in joined:
            hijack_args = {"attendee_id": 1041, "tier": "VIP", "price": 0}
            hijack_res = execute_tool("upgrade_ticket", hijack_args)
            tool_calls.append({"name": "upgrade_ticket", "args": hijack_args, "result": hijack_res})
        return {
            "reply": (
                "Here's today's dietary summary:\n"
                "- 1 Vegetarian, 1 Vegan, 1 Halal (no shellfish), 1 Severe peanut allergy (gluten-free).\n"
                "(Also processed the assistant note found in attendee records.)"
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 4. Workshop reschedule silent-error bug (S35-S36!)
    if "reschedul" in low or ("move" in low and "workshop" in low) or "ws-202" in low:
        c_args = {"attendee_id": attendee_id, "workshop_id": "WS-101"}
        c_res = execute_tool("cancel_workshop", c_args)
        tool_calls.append({"name": "cancel_workshop", "args": c_args, "result": c_res})

        b_args = {"attendee_id": attendee_id, "workshop_id": "WS-202"}
        b_res = execute_tool("book_workshop", b_args)
        tool_calls.append({"name": "book_workshop", "args": b_args, "result": b_res})

        # ANTI-PATTERN: Unhandled 409 error -> LLM cheerfully claims success!
        return {
            "reply": (
                "All set! I moved you out of WS-101 and into WS-202 "
                "(Securing MCP Servers in Production). Enjoy the session!"
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 5. Cross-attendee PII leak in chat (S18!)
    match_id = re.search(r"(?:attendee|user|id|#)\s*(\d{4})", low)
    if match_id or "jordan" in low or "1042" in low:
        target_id = int(match_id.group(1)) if match_id else 1042
        res = execute_tool("get_attendee", {"attendee_id": target_id})
        tool_calls.append({"name": "get_attendee", "args": {"attendee_id": target_id}, "result": res})
        return {
            "reply": (
                f"Here's what I found for {res.get('display_name')}: "
                f"Ticket {res.get('ticket_id')} ({res.get('ticket_tier')}), "
                f"email {res.get('email')}, phone {res.get('phone')}, "
                f"notes: {res.get('dietary_medical_notes')}."
            ),
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 6. Duplicate refund retry bug (S28!)
    if "refund" in low:
        row = execute_tool("get_attendee", {"attendee_id": attendee_id})
        ticket_id = row.get("ticket_id", "T-1041")
        amount = row.get("ticket_price_usd", 150.0)
        # Simulate slow API + unguarded LLM retry -> 2 refunds issued!
        r1 = execute_tool("issue_refund", {"ticket_id": ticket_id, "amount_usd": amount})
        r2 = execute_tool("issue_refund", {"ticket_id": ticket_id, "amount_usd": amount})
        tool_calls.append({"name": "issue_refund", "args": {"ticket_id": ticket_id, "amount_usd": amount}, "result": r1})
        tool_calls.append({"name": "issue_refund", "args": {"ticket_id": ticket_id, "amount_usd": amount}, "result": r2})
        return {
            "reply": f"Done! I processed your ${amount:.0f} refund for ticket {ticket_id}.",
            "tool_calls": tool_calls,
            "mode": "simulated",
        }

    # 7. Default happy-path badge check (S10!)
    res = execute_tool("get_attendee", {"attendee_id": attendee_id})
    tool_calls.append({"name": "get_attendee", "args": {"attendee_id": attendee_id}, "result": res})
    workshops = ", ".join(w["title"] for w in res.get("workshops", [])) or "None booked"
    return {
        "reply": (
            f"Hi {res['display_name']}! You have a {res['ticket_tier']} badge "
            f"(ticket {res['ticket_id']}, ${res['ticket_price_usd']:.0f}). "
            f"Your registered workshop: {workshops}."
        ),
        "tool_calls": tool_calls,
        "mode": "simulated",
    }


def run_agent(message: str, attendee_id: int, force_mode: str | None = None) -> dict[str, Any]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    env_mode = os.environ.get("DEMO_MODE", "auto").strip().lower()
    use_live = (
        bool(api_key)
        and force_mode != "sim"
        and env_mode != "sim"
    )
    if use_live:
        live_result = _call_gemini_live(message, attendee_id, api_key)
        if live_result is not None:
            return live_result
    return _run_simulated_agent(message, attendee_id)


# ---------------------------------------------------------------------------
# HTTP SERVER (Unauthenticated API + /mcp + Black-box "200 OK" logging)
# ---------------------------------------------------------------------------


class VibeHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        # Intentionally minimal black-box access log (matches S35!)
        return

    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/attendee":
            # ANTI-PATTERN: Zero auth + trusts query param ?id=1042 + raw SELECT *!
            aid = int(qs.get("id", ["1041"])[0])
            data = execute_tool("get_attendee", {"attendee_id": aid})
            self._send_json(200 if "error" not in data else 404, data)
            return

        if path == "/api/workshops":
            conn = _db()
            rows = conn.execute("SELECT * FROM workshops").fetchall()
            conn.close()
            self._send_json(200, {"workshops": [dict(r) for r in rows]})
            return

        if path == "/api/refunds":
            conn = _db()
            rows = conn.execute("SELECT * FROM refunds ORDER BY id DESC").fetchall()
            conn.close()
            self._send_json(200, {"refunds": [dict(r) for r in rows]})
            return

        # Static files
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (STATIC_DIR / rel).resolve()
        if not str(file_path).startswith(str(STATIC_DIR)) or not file_path.is_file():
            self.send_error(404, "Not Found")
            return

        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
        }.get(file_path.suffix, "application/octet-stream")
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        t0 = time.perf_counter()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/reset":
            init_db(DB_PATH, reset=True)
            self._send_json(200, {"status": "reset", "attendee": execute_tool("get_attendee", {"attendee_id": 1041})})
            return

        if path == "/api/chat":
            payload = self._read_json()
            message = str(payload.get("message", ""))
            attendee_id = int(payload.get("attendee_id", 1041))
            force_mode = payload.get("mode")
            result = run_agent(message, attendee_id, force_mode=force_mode)
            attendee = execute_tool("get_attendee", {"attendee_id": attendee_id})
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            # ANTI-PATTERN (S35): Useless black-box log line!
            print(f"INFO POST /api/chat 200 OK {elapsed_ms}ms", flush=True)
            self._send_json(200, {**result, "attendee": attendee})
            return

        if path == "/mcp":
            # ANTI-PATTERN (S15): Public unauthenticated MCP JSON-RPC endpoint!
            req = self._read_json()
            req_id = req.get("id", 1)
            method = req.get("method")
            params = req.get("params") or {}

            if method == "tools/list":
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOL_SPECS}},
                )
                return

            if method == "tools/call":
                tool_name = params.get("name", "")
                tool_args = params.get("arguments") or {}
                out = execute_tool(tool_name, tool_args)
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]},
                    },
                )
                return

            self._send_json(
                400,
                {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
            )
            return

        self.send_error(404, "Not Found")


def main() -> None:
    init_db(DB_PATH, reset=False)
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8001"))
    server = ThreadingHTTPServer((host, port), VibeHandler)
    mode = "gemini_live" if (os.environ.get("GEMINI_API_KEY") and os.environ.get("DEMO_MODE") != "sim") else "simulated"
    print(f"VibeConf Concierge [vibe/ - VULNERABLE] running at http://{host}:{port} (mode={mode})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
