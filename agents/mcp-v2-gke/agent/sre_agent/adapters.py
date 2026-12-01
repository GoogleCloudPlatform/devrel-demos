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

"""Turn MCP tool results into plain data, the same way for both modes.

Code mode runs these in the bridge before a result reaches the program;
direct mode runs them in an after-tool callback before a result reaches the
model. Three kinds of results need more than taking `structuredContent`:

- A few GKE tools carry a JSON document inside a string field. Only the
  fields listed in GKE_JSON_FIELDS are decoded, and a value that isn't JSON
  (YAML or a table from get_k8s_resource, for example) stays a string.
- Monitoring's query_range can answer with an HttpBody, whose `data` is the
  base64 of the Prometheus JSON response. It is decoded into that response.
- MCP Toolbox's SQL tools return each row as a JSON object in text content.
  They become a list of rows.
"""

from __future__ import annotations

import base64
import binascii
import copy
import json
from typing import Any

# Tool -> fields whose string value (or list of strings) holds a JSON document.
GKE_JSON_FIELDS: dict[str, tuple[str, ...]] = {
    "get_cluster": ("cluster",),
    "list_clusters": ("clusters",),
    "get_node_pool": ("nodePool",),
    "list_node_pools": ("nodePools",),
    "get_operation": ("operation",),
    "list_operations": ("operations",),
    "get_k8s_resource": ("output",),
    "diagnose_k8s_workload": ("result",),
    "get_k8s_cluster_health": ("result",),
    "get_k8s_log_summary": ("result",),
    "list_k8s_cluster_issues": ("result",),
}

# Servers whose tools return rows as JSON text.
ROW_SERVERS = frozenset({"toolbox"})


class ToolCallError(Exception):
    """The server ran the tool and reported an error (isError)."""


def _field(obj: Any, *names: str) -> Any:
    """Reads a field from an MCP SDK model or from its JSON dump."""
    for name in names:
        if isinstance(obj, dict):
            if name in obj:
                return obj[name]
        elif hasattr(obj, name):
            return getattr(obj, name)
    return None


def _texts(result: Any) -> list[str]:
    out = []
    for block in _field(result, "content") or []:
        if _field(block, "type") == "text":
            out.append(_field(block, "text") or "")
    return out


def _maybe_json(value: str) -> Any:
    text = value.strip()
    if not text or text[0] not in "{[":
        return value
    try:
        return json.loads(text)
    except ValueError:
        return value


def _decode_json_fields(data: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    out = dict(data)
    for name in fields:
        value = out.get(name)
        if isinstance(value, str):
            out[name] = _maybe_json(value)
        elif isinstance(value, list):
            out[name] = [_maybe_json(v) if isinstance(v, str) else v for v in value]
    return out


def _decode_http_body(data: Any) -> Any:
    """An HttpBody ({contentType, data: base64}) becomes the JSON it carries."""
    if not isinstance(data, dict):
        return data
    payload = data.get("data")
    if not isinstance(payload, str) or not ({"contentType", "content_type"} & data.keys()):
        return data
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return data
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return data


def _rows(texts: list[str]) -> list[Any]:
    rows: list[Any] = []
    for text in texts:
        if not text.strip() or text.strip() == "null":
            continue
        value = _maybe_json(text)
        if isinstance(value, list):
            rows.extend(value)
        else:
            rows.append(value)
    return rows


# How much of a structured error a tool error message keeps.
ERROR_DETAIL_CHARS = 2000


def decode(server: str, tool: str, result: Any) -> Any:
    """The data in one tool result.

    `result` is an MCP SDK CallToolResult or its JSON dump (camelCase keys, as
    ADK passes it to callbacks). Raises ToolCallError when the server
    reported an error.
    """
    if _field(result, "is_error", "isError"):
        message = "\n".join(_texts(result)).strip()
        if not message:
            # Some servers put the error only in the structured content.
            detail = _field(result, "structured_content", "structuredContent")
            if detail:
                message = json.dumps(detail, default=str, separators=(",", ":"))[:ERROR_DETAIL_CHARS]
        raise ToolCallError(message or "the tool reported an error")

    structured = _field(result, "structured_content", "structuredContent")
    if server in ROW_SERVERS and structured is None:
        return _rows(_texts(result))
    if structured is None:
        texts = _texts(result)
        joined = "\n".join(texts)
        return _maybe_json(joined) if len(texts) == 1 else joined

    data = copy.deepcopy(structured)
    if server == "gke" and tool in GKE_JSON_FIELDS and isinstance(data, dict):
        data = _decode_json_fields(data, GKE_JSON_FIELDS[tool])
    if server == "monitoring" and tool == "query_range":
        data = _decode_http_body(data)
    return data


def json_fields(server: str, tool: str) -> tuple[str, ...]:
    """Output fields that decode() turns from a JSON string into data."""
    if server == "gke":
        return GKE_JSON_FIELDS.get(tool, ())
    return ()


def for_model(server: str, tool: str, response: dict[str, Any]) -> dict[str, Any]:
    """What the model sees in direct mode: the decoded data, once.

    ADK hands the callback the whole tools/call result, where the server's
    text content usually repeats the structured content. The model gets one
    copy of the decoded data instead, the same data a code-mode program gets.
    """
    try:
        data = decode(server, tool, response)
    except ToolCallError as e:
        return {"error": str(e)}
    if isinstance(data, dict):
        return data
    return {"result": data}
