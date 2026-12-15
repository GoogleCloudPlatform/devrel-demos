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

from fastapi.testclient import TestClient

from main import app


def test_health_healthy_mode(monkeypatch):
    monkeypatch.setenv("SIMULATE_FAILURE", "false")
    monkeypatch.setenv("K_REVISION", "pay-gw-prod-healthy")
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "HEALTHY"
    assert body["revision"] == "pay-gw-prod-healthy"


def test_health_canary_failure_mode(monkeypatch):
    monkeypatch.setenv("SIMULATE_FAILURE", "true")
    monkeypatch.setenv("K_REVISION", "pay-gw-prod-canary-fail")
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "UNHEALTHY"
    assert "connection pool exhaustion" in body["error"]
