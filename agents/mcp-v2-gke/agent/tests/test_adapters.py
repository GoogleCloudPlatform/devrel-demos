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

"""Adapters: both modes get the same decoded data from the same tool result."""

import base64
import json

import pytest
from conftest import FIXTURES
from mcp import types

from sre_agent import adapters


def result(structured=None, texts=(), is_error=False):
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=t) for t in texts],
        structured_content=structured,
        is_error=is_error,
    )


def adk_dump(r):
    """The shape ADK passes to an after-tool callback (camelCase keys)."""
    return r.model_dump(mode="json", by_alias=True, exclude_none=True)


def test_structured_content_passes_through_unchanged():
    data = {"p95_ms": 9900, "slo": {"status": "breach"}}
    r = result(data, [json.dumps(data)])
    assert adapters.decode("fleet", "get_service_health", r) == data
    assert adapters.decode("fleet", "get_service_health", adk_dump(r)) == data


def test_gke_json_string_fields_are_decoded_only_on_the_allowlist():
    pool = {"name": "l4", "autoscaling": {"totalMaxNodeCount": 1}}
    r = result({"nodePool": json.dumps(pool), "errors": []})
    assert adapters.decode("gke", "get_node_pool", r) == {"nodePool": pool, "errors": []}
    # list_* tools carry a list of JSON strings.
    r = result({"operations": [json.dumps({"name": "op-1"}), json.dumps({"name": "op-2"})]})
    assert adapters.decode("gke", "list_operations", r)["operations"] == [{"name": "op-1"}, {"name": "op-2"}]
    # A string field that isn't on the allowlist stays a string, even if it looks like JSON.
    r = result({"events": json.dumps([{"reason": "BackOff"}])})
    assert isinstance(adapters.decode("gke", "list_k8s_events", r)["events"], str)


def test_gke_resource_output_is_decoded_only_when_it_is_json():
    yaml_text = "apiVersion: apps/v1\nkind: Deployment\n"
    assert adapters.decode("gke", "get_k8s_resource", result({"output": yaml_text}))["output"] == yaml_text
    doc = {"kind": "Deployment", "spec": {"replicas": 1}}
    assert adapters.decode("gke", "get_k8s_resource", result({"output": json.dumps(doc)}))["output"] == doc
    assert adapters.decode("gke", "get_k8s_resource", result({"output": "{not json"}))["output"] == "{not json"


def test_monitoring_query_range_http_body_is_decoded():
    prom = {"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}, "values": [[1, "2"]]}]}}
    body = {"contentType": "application/json", "data": base64.b64encode(json.dumps(prom).encode()).decode()}
    assert adapters.decode("monitoring", "query_range", result(body)) == prom
    # The Prometheus response as structured content passes through.
    assert adapters.decode("monitoring", "query_range", result(prom)) == prom
    # Something that only looks like an HttpBody stays as it is.
    odd = {"contentType": "text/plain", "data": "not base64 !!"}
    assert adapters.decode("monitoring", "query_range", result(odd)) == odd


def test_toolbox_rows_from_captured_results():
    with open(FIXTURES / "calls" / "toolbox.json", encoding="utf-8") as f:
        calls = json.load(f)
    found = adapters.decode("toolbox", "search_runbooks", calls['search_runbooks:{"symptom": "latency"}'])
    assert isinstance(found, list) and found[0]["id"] == "RB-104"
    assert {"id", "title", "symptoms", "preconditions", "action"} <= set(found[0])
    incidents = adapters.decode("toolbox", "recent_incidents",
                                calls['recent_incidents:{"service": "gemma-serve", "limit": 2}'])
    assert len(incidents) == 2 and incidents[0]["runbook_id"] == "RB-104"
    assert adapters.decode("toolbox", "search_runbooks",
                           calls['search_runbooks:{"symptom": "nothing-matches-this"}']) == []


def test_errors_raise_in_code_mode_and_become_error_results_in_direct_mode():
    r = result(texts=["no such service"], is_error=True)
    with pytest.raises(adapters.ToolCallError, match="no such service"):
        adapters.decode("fleet", "get_pod_status", r)
    assert adapters.for_model("fleet", "get_pod_status", adk_dump(r)) == {"error": "no such service"}


def test_an_error_without_text_shows_the_structured_error():
    r = result(structured={"error": {"code": 400, "message": "invalid PromQL expression"}}, is_error=True)
    with pytest.raises(adapters.ToolCallError, match="invalid PromQL expression"):
        adapters.decode("monitoring", "query_range", r)
    assert "invalid PromQL" in adapters.for_model("monitoring", "query_range", r)["error"]
    with pytest.raises(adapters.ToolCallError, match="the tool reported an error"):
        adapters.decode("monitoring", "query_range", result(is_error=True))


def test_direct_mode_gets_one_copy_of_the_data():
    data = {"pods": [{"name": "a"}]}
    dumped = adk_dump(result(data, [json.dumps(data)]))
    assert "content" in dumped and "structuredContent" in dumped
    assert adapters.for_model("fleet", "get_pod_status", dumped) == data
    rows = adk_dump(result(texts=[json.dumps({"id": "RB-104"})]))
    assert adapters.for_model("toolbox", "get_runbook", rows) == {"result": [{"id": "RB-104"}]}
