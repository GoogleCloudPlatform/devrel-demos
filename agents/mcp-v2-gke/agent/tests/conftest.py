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

"""Shared setup for the agent tests. Nothing here talks to Google Cloud or a model."""

import atexit
import json
import os
import pathlib
import shutil
import sys
import tempfile

import pytest

AGENT_DIR = pathlib.Path(__file__).resolve().parents[1]
TESTS_DIR = pathlib.Path(__file__).resolve().parent
FIXTURES = TESTS_DIR / "fixtures"
for p in (str(AGENT_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

# Keep the tests off any real telemetry endpoint or credentials: no
# GOOGLE_APPLICATION_CREDENTIALS, an empty gcloud configuration directory (so
# no Application Default Credentials file is found) and no metadata-server
# lookup (google-auth reads NO_GCE_CHECK when it is first imported).
for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "GOOGLE_APPLICATION_CREDENTIALS"):
    os.environ.pop(name, None)
_NO_GCLOUD_CONFIG = tempfile.mkdtemp(prefix="no-gcloud-config-")
atexit.register(shutil.rmtree, _NO_GCLOUD_CONFIG, ignore_errors=True)
os.environ["CLOUDSDK_CONFIG"] = _NO_GCLOUD_CONFIG
os.environ["NO_GCE_CHECK"] = "true"


def load_tools(server):
    with open(FIXTURES / "tools_list" / f"{server}.json", encoding="utf-8") as f:
        return json.load(f)["tools"]


@pytest.fixture
def settings():
    from sre_agent.config import Settings

    return Settings(
        project="example-project",
        cluster="mcp-v2",
        cluster_location="us-central1-a",
        fleet_ops_url="http://127.0.0.1:9/mcp",
        toolbox_url="http://127.0.0.1:9/toolbox/mcp",
        bridge_url="http://127.0.0.1:9/",
    )
