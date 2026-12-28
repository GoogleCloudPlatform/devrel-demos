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

FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ./
COPY seed_repo /opt/seed_repo

ENV PYTHONUNBUFFERED=1
ENV APP_VERSION=v3
ENV WORKSPACE_DIR=/workspace
ENV TEST_RUNNER_URL=http://127.0.0.1:8081
ENV PR_GATE_URL=http://pr-gate.coding-fleet.svc.cluster.local:8080

EXPOSE 80
CMD ["python", "app.py"]
