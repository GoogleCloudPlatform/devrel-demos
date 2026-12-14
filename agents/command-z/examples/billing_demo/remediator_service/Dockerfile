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

# Privileged Remediator & Control Console Service (Billing Demo)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    GOOGLE_API_USE_CLIENT_CERTIFICATE=false \
    COMMAND_Z_RUNTIME_MODE=cloud_run

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY command_z ./command_z
COPY examples/__init__.py ./examples/
COPY examples/billing_demo ./examples/billing_demo

RUN useradd --create-home --uid 10001 consoleuser \
    && chown -R consoleuser:consoleuser /app

USER consoleuser

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn examples.billing_demo.remediator_service.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
