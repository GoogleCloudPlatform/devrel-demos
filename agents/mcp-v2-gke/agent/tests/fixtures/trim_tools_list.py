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

"""Trim captured tools/list results into the test fixtures.

`make smoke-mcp` saves each Google-managed server's tools/list result in
out/fixtures/tools_list (gitignored). This keeps the agent's read tools only
and shortens descriptions (two sentences for each tool and its parameters, one
elsewhere); types, enums, required lists and $defs stay as they are, so the
stub generator sees the real shapes.

Usage: python3 agent/tests/fixtures/trim_tools_list.py out/fixtures/tools_list agent/tests/fixtures/tools_list
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..")))

from sre_agent import servers  # noqa: E402  pylint: disable=wrong-import-position
from sre_agent.codemode import stubgen  # noqa: E402  pylint: disable=wrong-import-position

KEEP = {
    "gke": servers.GKE_READ_TOOLS + servers.GKE_DIAGNOSIS_TOOLS,
    "monitoring": servers.MONITORING_READ_TOOLS,
    "logging": servers.LOGGING_READ_TOOLS,
    "trace": servers.TRACE_READ_TOOLS,
}


def short(text, sentences=1):
    return stubgen.summary(text, 240 if sentences > 1 else 160, sentences)


def trim(node, key=None):
    """Shortens every description to one sentence (field names under "properties" stay)."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "description" and isinstance(v, str) and key != "properties":
                out[k] = short(v)
            else:
                out[k] = trim(v, k)
        return out
    if isinstance(node, list):
        return [trim(v, key) for v in node]
    return node


def trim_tool(tool):
    """Two sentences for the tool and its parameters (stubs show them), one elsewhere."""
    out = trim(tool)
    out["description"] = short(tool.get("description", ""), 2)
    params = (tool.get("inputSchema") or {}).get("properties") or {}
    for name, schema in params.items():
        if isinstance(schema, dict) and isinstance(schema.get("description"), str):
            out["inputSchema"]["properties"][name]["description"] = short(schema["description"], 2)
    return out


def main(src, dst):
    os.makedirs(dst, exist_ok=True)
    for server, keep in KEEP.items():
        path = os.path.join(src, f"{server}.json")
        if not os.path.exists(path):
            print(f"skipped {server}: {path} not found")
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        tools = [trim_tool(t) for t in data["tools"] if t["name"] in keep]
        out = {"server": server, "url": data.get("url", ""), "tools": tools}
        with open(os.path.join(dst, f"{server}.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1, sort_keys=True)
            f.write("\n")
        print(f"{server}: {len(tools)} tools")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
