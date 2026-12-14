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

"""Environment-driven configuration for Command-Z (Cloud Run and local modes)."""

from __future__ import annotations

import os
from pathlib import Path

# Load optional local .env file without overwriting explicit environment variables.
_ROOT_DIR = Path(__file__).resolve().parent.parent
_ENV_PATH = _ROOT_DIR / ".env"
if _ENV_PATH.is_file():
    for _raw in _ENV_PATH.read_text(encoding="utf-8").splitlines():
        _line = _raw.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _v = _line.split("=", 1)
        os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

# Disable client-certificate auto-negotiation unless explicitly configured for mTLS endpoints.
os.environ.setdefault("GOOGLE_API_USE_CLIENT_CERTIFICATE", "false")


def is_truthy(raw: str | None) -> bool:
    return (raw or "").strip().lower() in {"1", "true", "yes", "on"}


PROJECT_ID = os.environ.get("COMMAND_Z_PROJECT_ID", os.environ.get("GOOGLE_CLOUD_PROJECT", "")).strip()
LOCATION = os.environ.get("COMMAND_Z_LOCATION", "us-central1").strip() or "us-central1"

SPANNER_INSTANCE = os.environ.get("COMMAND_Z_SPANNER_INSTANCE", "command-z").strip()
SPANNER_DATABASE = os.environ.get("COMMAND_Z_SPANNER_DATABASE", "command_z").strip()
CHANGE_STREAM_NAME = os.environ.get("COMMAND_Z_CHANGE_STREAM", "AgentAuditStream").strip()

GCS_BUCKET = os.environ.get("COMMAND_Z_GCS_BUCKET", "").strip()
TASKS_QUEUE = os.environ.get("COMMAND_Z_TASKS_QUEUE", "command-z-outbox").strip()

# Models: Gemini 4 Hydrogen for fast agent tool-calling, Gemini 4 Neon for independent anomaly audit.
AGENT_MODEL = os.environ.get("COMMAND_Z_AGENT_MODEL", "gemini-4-hydrogen").strip()
SCANNER_MODEL = os.environ.get("COMMAND_Z_SCANNER_MODEL", "gemini-4-neon").strip()

# Cloud Tasks hold window in seconds for bulk or untrusted deferred tasks.
HOLD_WINDOW_SECONDS = int(os.environ.get("COMMAND_Z_HOLD_SECONDS", "90"))

# Service runtime & topology configuration.
RUNTIME_MODE = os.environ.get(
    "COMMAND_Z_RUNTIME_MODE",
    "cloud_run" if os.environ.get("K_SERVICE") else "local",
).strip().lower()
SERVICE_NAME = os.environ.get("K_SERVICE", "command-z-local").strip()

PORT = int(os.environ.get("PORT", os.environ.get("COMMAND_Z_PORT", "8800")))
BIND_HOST = os.environ.get("COMMAND_Z_BIND_HOST", "127.0.0.1").strip() or "127.0.0.1"
PUBLIC_HOST = os.environ.get("COMMAND_Z_PUBLIC_HOST", "localhost").strip()
ALLOW_UNLABELED_RESET = is_truthy(os.environ.get("COMMAND_Z_ALLOW_UNLABELED_RESET", "false"))

# Inter-service URLs (populated in Cloud Run mode; empty falls back to in-process local orchestration).
AGENT_SERVICE_URL = os.environ.get("COMMAND_Z_AGENT_URL", "").strip().rstrip("/")
GATEWAY_SERVICE_URL = os.environ.get("COMMAND_Z_GATEWAY_URL", "").strip().rstrip("/")
CONSOLE_SERVICE_URL = os.environ.get("COMMAND_Z_CONSOLE_URL", "").strip().rstrip("/")

# Caller authentication settings for Gateway & Agent services.
AUTH_MODE = os.environ.get(
    "COMMAND_Z_AUTH_MODE",
    "oidc" if RUNTIME_MODE == "cloud_run" else "local",
).strip().lower()
TRUST_CLOUD_RUN_IAM = is_truthy(os.environ.get("COMMAND_Z_TRUST_CLOUD_RUN_IAM", "false"))
OIDC_AUDIENCE = os.environ.get("COMMAND_Z_OIDC_AUDIENCE", "").strip()
ALLOWED_AGENT_PRINCIPALS = os.environ.get("COMMAND_Z_ALLOWED_AGENT_PRINCIPALS", "").strip()
ALLOWED_ADMIN_PRINCIPALS = os.environ.get("COMMAND_Z_ALLOWED_ADMIN_PRINCIPALS", "").strip()
ALLOWED_TASKS_PRINCIPALS = os.environ.get("COMMAND_Z_ALLOWED_TASKS_PRINCIPALS", "").strip()

# Cloud Tasks OIDC webhook target (points to live Cloud Run command-z-gateway /v1/outbox/dispatch when configured).
OUTBOX_WEBHOOK_URL = os.environ.get(
    "COMMAND_Z_OUTBOX_WEBHOOK_URL",
    f"{GATEWAY_SERVICE_URL}/v1/outbox/dispatch"
    if GATEWAY_SERVICE_URL
    else f"https://{PUBLIC_HOST}:{PORT}/api/outbox/dispatch",
).strip()
TASKS_OIDC_SERVICE_ACCOUNT = os.environ.get("COMMAND_Z_TASKS_OIDC_SA", "").strip()
TASKS_OIDC_AUDIENCE = os.environ.get("COMMAND_Z_TASKS_OIDC_AUDIENCE", "").strip()

# Cloud Trace export toggle (enabled by default whenever PROJECT_ID is set).
ENABLE_CLOUD_TRACE = is_truthy(os.environ.get("COMMAND_Z_ENABLE_CLOUD_TRACE", "true"))

# Display metadata for architecture inspection (set by deploy.sh or .env).
DEPLOYED_AGENT_PRINCIPAL = os.environ.get("COMMAND_Z_DEPLOYED_AGENT_PRINCIPAL", "").strip()
DEPLOYED_GATEWAY_SA = os.environ.get("COMMAND_Z_DEPLOYED_GATEWAY_SA", "").strip()
DEPLOYED_REMEDIATOR_SA = os.environ.get("COMMAND_Z_DEPLOYED_REMEDIATOR_SA", "").strip()
DEPLOYED_TASKS_SA = os.environ.get("COMMAND_Z_DEPLOYED_TASKS_SA", "").strip()
