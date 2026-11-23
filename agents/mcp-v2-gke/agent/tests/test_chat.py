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

"""The REPL and the server: the REPL drives ADK's API server, including the
approval pause, and the server lists both modes as apps."""

import json
import textwrap

import pytest
from conftest import AGENT_DIR
from conftest import TESTS_DIR
from fakes import ThreadedServer
from fakes import env
from fakes import free_port
from fleet_gateway import gateway  # noqa: F401  pylint: disable=unused-import
from google.adk.cli.fast_api import get_fast_api_app
from starlette.testclient import TestClient

from sre_agent import agent as agent_mod
from sre_agent import chat
from sre_agent import serve


def test_describe_prints_calls_results_and_collects_approvals():
    lines = []
    event = {"author": "sre_code", "content": {"parts": [
        {"functionCall": {"name": "run_program", "args": {"code": "print(1)\nprint(2)"}}},
        {"functionResponse": {"name": "run_program", "response": {
            "exit_code": 0, "stdout": '{"cause": "MAX_NUM_SEQS"}', "tool_calls": 7, "tool_errors": 0,
            "refused_calls": 0}}},
        {"functionCall": {"id": "adk-1", "name": "adk_request_confirmation",
                          "args": {"toolConfirmation": {"hint": "rollback gemma-serve"}}}},
        {"text": "Rolled back."},
    ]}}
    asks = chat.describe(event, lines.append)
    assert asks and asks[0]["id"] == "adk-1"
    joined = "\n".join(lines)
    assert "-> run_program(code=<17 chars>)" in joined and "print(2)" in joined
    assert "exit 0, 7 tool calls" in joined and "MAX_NUM_SEQS" in joined
    assert "agent> Rolled back." in joined
    assert chat.confirmation_reply(asks[0], True) == {
        "functionResponse": {"id": "adk-1", "name": "adk_request_confirmation", "response": {"confirmed": True}}}


@pytest.fixture
def approver_server(gateway, tmp_path):  # noqa: F811
    apps = tmp_path / "apps" / "approver"
    apps.mkdir(parents=True)
    (apps / "__init__.py").write_text("from . import agent\n")
    (apps / "agent.py").write_text(textwrap.dedent(f"""\
        import sys
        sys.path[:0] = [{str(AGENT_DIR)!r}, {str(TESTS_DIR)!r}]
        from google.adk.agents import LlmAgent
        from fakes import approval_script_llm
        from sre_agent import approvals
        from sre_agent.config import Settings

        settings = Settings(fleet_ops_url={gateway["url"]!r}, fleet_ops_token_file={gateway["token_file"]!r})
        root_agent = LlmAgent(name="approver", model=approval_script_llm(), instruction="test",
                              tools=approvals.make_tools(approvals.Approvals(approvals.FleetWriter(settings))))
        """))
    app = get_fast_api_app(agents_dir=str(tmp_path / "apps"), web=False, session_service_uri="memory://",
                           artifact_service_uri="memory://", memory_service_uri="memory://",
                           use_local_storage=False)
    with ThreadedServer(app) as srv:
        yield srv.base


@pytest.mark.parametrize("approve", [True, False])
def test_repl_answers_the_approval_through_the_api_server(approver_server, approve):
    client = chat.AgentClient(approver_server, "approver")
    client.new_session()
    lines, prompts = [], []

    def ask_user(prompt):
        prompts.append(prompt)
        return approve

    chat.converse(client, "scale chat-api to 2 replicas", ask_user, lines.append)
    joined = "\n".join(lines)
    assert "-> create_change_plan(" in joined and "-> apply_change_plan(" in joined
    assert "? approval requested:" in joined and "replicas" in joined and len(prompts) == 1
    final = [l for l in lines if l.startswith("agent> result: ")][-1]
    assert json.loads(final[len("agent> result: "):])["applied"] is approve


def test_server_lists_both_modes_and_starts_the_bridge(tmp_path):
    port = free_port()
    with env(GOOGLE_CLOUD_PROJECT="example-project", BRIDGE_PORT=str(port), BRIDGE_HOST="127.0.0.1",
             FLEET_OPS_URL="http://127.0.0.1:9/mcp", TOOLBOX_URL="http://127.0.0.1:9/toolbox/mcp",
             POD_IP="127.0.0.1"):
        agent_mod.set_runtime(None)
        try:
            app = serve.build_app("127.0.0.1", 8000)
            # adk web bound to loopback answers only loopback Host headers (what
            # kubectl port-forward and the in-pod REPL send).
            with TestClient(app, base_url="http://127.0.0.1:8000") as client:
                assert sorted(client.get("/list-apps").json()) == ["sre_code", "sre_direct"]
                with TestClient(app, base_url="http://attacker.example") as other:
                    assert other.get("/list-apps").status_code == 403
                import httpx
                r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=5)
                assert r.json() == {"status": "ok"}
                assert agent_mod.runtime().settings.bridge_url == f"http://127.0.0.1:{port}"
        finally:
            agent_mod.set_runtime(None)
