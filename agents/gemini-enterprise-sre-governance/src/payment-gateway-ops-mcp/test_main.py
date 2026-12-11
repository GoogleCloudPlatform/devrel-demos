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

import httpx

import main


def test_rollback_rejects_invalid_token():
    result = main.execute_rollback_rb_pay_418(approval_token="WRONG-TOKEN")
    assert result["status"] == "REJECTED"


def test_health_unconfigured_url():
    result = main._probe_target_service("")
    assert result["status"] == "UNCONFIGURED"


def test_probe_handles_request_error(monkeypatch):
    def _raise(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx.Client, "get", _raise)
    result = main._probe_target_service("https://example.invalid", samples=2)
    assert result["error_rate_pct"] == 100.0
    assert result["status_counts"] == {"error": 2}
    assert result["p50_latency_ms"] == 0.0
    assert result["p99_latency_ms"] == 0.0
    assert result["slo_status"] == "FAIL_DEGRADED"
