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

# Tool Gateway Service (Execution SA only: no storage.objects.restore, no cloudtasks.tasks.delete)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8081 \
    GOOGLE_API_USE_CLIENT_CERTIFICATE=false \
    COMMAND_Z_RUNTIME_MODE=cloud_run

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY command_z ./command_z
COPY examples/__init__.py ./examples/
COPY examples/billing_demo/__init__.py examples/billing_demo/tool_registry.py examples/billing_demo/billing_store.py examples/billing_demo/billing_connectors.py ./examples/billing_demo/
COPY examples/billing_demo/gateway_service ./examples/billing_demo/gateway_service

RUN useradd --create-home --uid 10001 gatewayuser \
    && chown -R gatewayuser:gatewayuser /app

USER gatewayuser

EXPOSE 8081

CMD ["sh", "-c", "exec uvicorn examples.billing_demo.gateway_service.app:app --host 0.0.0.0 --port ${PORT:-8081}"]
