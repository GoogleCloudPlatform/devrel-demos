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

"""A terminal REPL for the agent server (an alternative to adk web).

It talks to the ADK API server that `python -m sre_agent.serve` runs on
127.0.0.1:8000 in the agent pod (`make chat MODE=code|direct` starts it there
with kubectl exec), so both modes, the bridge and the sessions stay in one
process. It prints each tool call and result as they happen, and asks you
when the approval tool needs an answer.

Usage: python -m sre_agent.chat [--mode code|direct] [--server URL] [--prompt TEXT]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from typing import Any

import httpx

CONFIRMATION = "adk_request_confirmation"


def _get(d: dict[str, Any], *names: str) -> Any:
    for n in names:
        if n in d:
            return d[n]
    return None


def short(value: Any, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), default=str)
    text = " ".join(text.split()) if not isinstance(value, str) else text
    return text if len(text) <= limit else text[:limit] + f"... [{len(text)} chars]"


class AgentClient:
    """A small client for ADK's API server."""

    def __init__(self, server: str, app: str, user: str = "chat", timeout_s: float = 900.0) -> None:
        self.server = server.rstrip("/")
        self.app = app
        self.user = user
        self.http = httpx.Client(timeout=httpx.Timeout(timeout_s, connect=10.0))
        self.session_id = ""

    def new_session(self) -> str:
        r = self.http.post(f"{self.server}/apps/{self.app}/users/{self.user}/sessions", json={})
        r.raise_for_status()
        self.session_id = r.json()["id"]
        return self.session_id

    def run(self, parts: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        body = {"app_name": self.app, "user_id": self.user, "session_id": self.session_id,
                "new_message": {"role": "user", "parts": parts}, "streaming": False}
        with self.http.stream("POST", f"{self.server}/run_sse", json=body) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload:
                        yield json.loads(payload)


def describe(event: dict[str, Any], out: Callable[[str], None]) -> list[dict[str, Any]]:
    """Prints one event; returns the confirmation requests it carries."""
    if _get(event, "error", "errorMessage", "error_message"):
        out(f"  ! {_get(event, 'errorMessage', 'error_message', 'error')}")
    content = event.get("content") or {}
    asks = []
    for part in content.get("parts") or []:
        call = _get(part, "functionCall", "function_call")
        resp = _get(part, "functionResponse", "function_response")
        if call:
            if call.get("name") == CONFIRMATION:
                asks.append(call)
                continue
            args = call.get("args") or {}
            if "code" in args:
                out(f"  -> {call.get('name')}(code=<{len(args['code'])} chars>)")
                out("     " + "\n     ".join(args["code"].splitlines()))
            else:
                out(f"  -> {call.get('name')}({short(args, 200)})")
        elif resp:
            name, data = resp.get("name"), resp.get("response") or {}
            if name == CONFIRMATION:
                continue
            if name == "run_program" and isinstance(data, dict) and "exit_code" in data:
                out(f"  <- run_program: exit {data['exit_code']}, {data.get('tool_calls', 0)} tool calls, "
                    f"{data.get('tool_errors', 0)} failed, {data.get('refused_calls', 0)} refused")
                if data.get("stdout"):
                    out("     stdout: " + short(data["stdout"], 1500))
                if data.get("exit_code") and data.get("stderr_tail"):
                    out("     stderr: " + short(data["stderr_tail"], 800))
            else:
                out(f"  <- {name}: {short(data)}")
        elif part.get("text") and not part.get("thought"):
            if (event.get("author") or "") != "user":
                out("agent> " + part["text"].strip())
    return asks


def confirmation_reply(ask: dict[str, Any], approved: bool) -> dict[str, Any]:
    return {"functionResponse": {"id": ask.get("id"), "name": CONFIRMATION, "response": {"confirmed": approved}}}


def converse(client: AgentClient, text: str, ask_user: Callable[[str], bool], out: Callable[[str], None]) -> None:
    parts: list[dict[str, Any]] = [{"text": text}]
    while parts:
        asks: list[dict[str, Any]] = []
        for event in client.run(parts):
            asks += describe(event, out)
        parts = []
        for ask in asks:
            conf = (ask.get("args") or {}).get("toolConfirmation") or {}
            out("  ? approval requested:")
            for line in (conf.get("hint") or "").splitlines():
                out("    " + line)
            parts.append(confirmation_reply(ask, ask_user("    approve? [y/N] ")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["code", "direct"], default=os.environ.get("AGENT_MODE", "code"))
    parser.add_argument("--server", default=os.environ.get("AGENT_SERVER", "http://127.0.0.1:8000"))
    parser.add_argument("--prompt", help="ask one question and exit")
    args = parser.parse_args(argv)

    client = AgentClient(args.server, f"sre_{args.mode}", user=f"chat-{uuid.uuid4().hex[:6]}")
    try:
        client.new_session()
    except httpx.HTTPError as e:
        print(f"cannot reach the agent server at {args.server}: {e}", file=sys.stderr)
        return 1

    def ask_user(prompt: str) -> bool:
        try:
            return input(prompt).strip().lower() in ("y", "yes")
        except EOFError:
            return False

    if args.prompt:
        converse(client, args.prompt, ask_user, print)
        return 0
    print(f"SRE agent, {args.mode} mode. Ask a question; /new starts a new session, /quit exits.")
    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in ("/quit", "/exit"):
            return 0
        if text == "/new":
            client.new_session()
            print("(new session)")
            continue
        try:
            converse(client, text, ask_user, print)
        except httpx.HTTPError as e:
            print(f"  ! {e}")


if __name__ == "__main__":
    sys.exit(main())
