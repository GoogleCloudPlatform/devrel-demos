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

# Untrusted Agent Service (Cloud Run Agent Identity; zero Spanner/GCS/Cloud Tasks packages or IAM)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    GOOGLE_API_USE_CLIENT_CERTIFICATE=false \
    COMMAND_Z_RUNTIME_MODE=cloud_run

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastapi>=0.115.0,<0.130.0" \
    "uvicorn>=0.30.0" \
    "pydantic>=2.7.0" \
    "httpx>=0.27.0" \
    "requests>=2.32.0" \
    "google-auth>=2.35.0"

COPY command_z/__init__.py command_z/config.py command_z/connector.py command_z/auth.py command_z/telemetry.py command_z/vertex_client.py command_z/report.py command_z/spanner_planner.py ./command_z/
COPY examples/__init__.py ./examples/
COPY examples/billing_demo/__init__.py examples/billing_demo/tool_registry.py ./examples/billing_demo/
COPY examples/billing_demo/agent_service ./examples/billing_demo/agent_service

RUN useradd --create-home --uid 10001 agentuser \
    && chown -R agentuser:agentuser /app

USER agentuser

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn examples.billing_demo.agent_service.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
