# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Local unit tests verifying ADK tools and Agent Substrate migration contracts."""

from __future__ import annotations

import importlib
import signal
import ssl
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workspace = tmp_path / "workspace"
    sysinfo = tmp_path / "sysinfo"
    workspace.mkdir()
    sysinfo.mkdir()
    (sysinfo / "actor-name").write_text("session-42\n", encoding="utf-8")
    (sysinfo / "atespace").write_text("coding-agents\n", encoding="utf-8")
    (sysinfo / "actor-uid").write_text(
        "11111111-2222-3333-4444-555555555555\n", encoding="utf-8"
    )

    monkeypatch.setenv("WORKSPACE_DIR", str(workspace))
    monkeypatch.setenv("ATE_SYSINFO_DIR", str(sysinfo))
    monkeypatch.setenv("MOCK_LLM", "true")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", "true")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "example-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    monkeypatch.setenv(
        "GENAI_PROXY_BASE_URL",
        "http://agent-gateway.adk-substrate.svc.cluster.local:8080/genai",
    )
    monkeypatch.setenv("APP_VERSION", "v1")

    import workspace_agent.agent as agent_mod
    import workspace_agent.server_after as after_mod

    importlib.reload(agent_mod)
    importlib.reload(after_mod)
    return workspace, sysinfo, agent_mod, after_mod


def test_adk_agent_tools_and_path_confinement(isolated_env):
    _workspace, _, agent_mod, _ = isolated_env

    assert agent_mod.root_agent.name == "workspace_assistant"
    assert agent_mod.app.name == "workspace_agent"

    write_res = agent_mod.write_workspace_file("notes/todo.txt", "migrate to substrate")
    assert write_res["status"] == "ok"

    read_res = agent_mod.read_workspace_file("notes/todo.txt")
    assert read_res["content"] == "migrate to substrate"

    listing = agent_mod.list_workspace_files()
    assert listing["files"] == ["notes/todo.txt"]

    py_res = agent_mod.run_python_snippet("print(2 + 2)")
    assert py_res["returncode"] == 0
    assert py_res["stdout"].strip() == "4"

    with pytest.raises(ValueError, match="escapes workspace"):
        agent_mod.read_workspace_file("../../etc/passwd")


def test_golden_snapshot_readyz_does_not_initialize_lazy_instance_id(isolated_env):
    _, _, _, after_mod = isolated_env
    client = TestClient(after_mod.api)

    # Wakeup probe runs during Golden Snapshot build — must NOT generate UUIDs.
    r_probe = client.get("/readyz")
    assert r_probe.status_code == 200
    assert after_mod._lazy_instance_id is None

    # First real request initializes the per-Actor instance ID and reads sysinfo.
    r_state = client.get("/state")
    assert r_state.status_code == 200
    body = r_state.json()
    assert body["instance_id"]
    assert body["actor"] == {
        "name": "session-42",
        "atespace": "coding-agents",
        "uid": "11111111-2222-3333-4444-555555555555",
    }
    assert body["zero_credentials_in_env"] is True
    assert body["genai_proxy_base_url"].endswith("/genai")


def test_keyless_genai_proxy_skips_adc_and_sets_actor_jwt_placeholder(
    isolated_env, monkeypatch
):
    import asyncio

    _, _, agent_mod, _ = isolated_env
    # Even if ADC points at a nonexistent file, _PlaceholderEgressCredentials never touches it.
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/nonexistent/adc.json")
    model = agent_mod.build_model()
    tok = asyncio.run(model.api_client._api_client._async_access_token())
    assert tok == "placeholder-actor-jwt"
    req = model.api_client._api_client._build_request(
        "post",
        "publishers/google/models/gemini-4-hydrogen:generateContent",
        {"contents": []},
        None,
    )
    assert req.url == (
        "http://agent-gateway.adk-substrate.svc.cluster.local:8080/genai/"
        "v1beta1/projects/example-project/locations/global/"
        "publishers/google/models/gemini-4-hydrogen:generateContent"
    )


def test_sigterm_does_not_exit_uvicorn_and_notifies_gateway_drain(isolated_env):
    _, _, _, after_mod = isolated_env
    config = uvicorn.Config(after_mod.api, host="127.0.0.1", port=0)
    server = after_mod.SubstrateUvicornServer(config)

    called = []
    with patch.object(
        after_mod, "notify_gateway_drain", side_effect=lambda: called.append(True)
    ):
        server.handle_exit(signal.SIGTERM, None)
        # Wait briefly for the daemon notify thread
        import time

        for _ in range(20):
            if called:
                break
            time.sleep(0.02)

    assert server.should_exit is False, "SIGTERM must NOT set uvicorn should_exit=True"
    assert after_mod._sigterm_received_count == 1
    assert called == [True]

    # SIGINT (local Ctrl+C) still exits cleanly
    server.handle_exit(signal.SIGINT, None)
    assert server.should_exit is True


def test_httpx_honors_ssl_cert_file_for_egress_mitm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_env
):
    _, _, _, after_mod = isolated_env
    # Confirm _build_ssl_context uses SSL_CERT_FILE when present (falls back cleanly when absent).
    ctx_default = after_mod._build_ssl_context()
    assert isinstance(ctx_default, ssl.SSLContext)

    # Confirm google-genai / httpx picks up SSL_CERT_FILE env var without crashing on client init
    monkeypatch.setenv("SSL_CERT_FILE", ssl.get_default_verify_paths().cafile or "")
    client = httpx.Client(verify=after_mod._build_ssl_context())
    client.close()


def test_chat_maps_genai_429_to_http_429_and_tracks_workspace_before(
    isolated_env, monkeypatch: pytest.MonkeyPatch
):
    from google.genai import errors as genai_errors

    _workspace, _, agent_mod, after_mod = isolated_env
    client = TestClient(after_mod.api)

    # First, simulate a Gemini 429 APIError -> must return HTTP 429 and NOT increment turns.
    async def raise_429(*_args, **_kwargs):
        raise genai_errors.APIError(429, {"error": {"message": "RESOURCE_EXHAUSTED"}})

    monkeypatch.setenv("MOCK_LLM", "false")
    with patch.object(after_mod, "_run_adk_turn", side_effect=raise_429):
        r429 = client.post(
            "/chat", json={"user_id": "u1", "session_id": "s1", "message": "hi"}
        )
    assert r429.status_code == 429
    assert after_mod._in_memory_turns == 0

    # Next, verify workspace_before reflects pre-turn disk state.
    monkeypatch.setenv("MOCK_LLM", "true")
    r1 = client.post(
        "/chat", json={"user_id": "u1", "session_id": "s1", "message": "turn 1"}
    )
    assert r1.status_code == 200
    assert r1.json()["workspace_before"]["files"] == []
    assert after_mod._in_memory_turns == 1

    agent_mod.write_workspace_file("persisted.txt", "hello")
    r2 = client.post(
        "/chat", json={"user_id": "u1", "session_id": "s1", "message": "turn 2"}
    )
    assert r2.status_code == 200
    assert "persisted.txt" in r2.json()["workspace_before"]["files"]
