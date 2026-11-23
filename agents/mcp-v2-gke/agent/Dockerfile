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

# The SRE agent image: adk web, the tool bridge and the terminal REPL.
# Dependencies come from PyPI as published, pinned in requirements.txt. A host
# with its own pip configuration can lend it to the build as the BuildKit
# secret "pip.conf" (make images does that when it finds one); secrets never
# end up in the image or its history.
FROM python:3.13.18-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN --mount=type=secret,id=pip.conf,target=/etc/pip.conf \
    pip install --no-compile -r requirements.txt \
    && python -m compileall -q /usr/local/lib/python3.13/site-packages

COPY sre_agent/ sre_agent/
COPY apps/ apps/
RUN python -m compileall -q sre_agent apps

# A non-root user with a fixed UID, so Kubernetes can check runAsNonRoot.
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /tmp agent
USER 10001:10001
ENV HOME=/tmp PYTHONPATH=/app

EXPOSE 8000 9000
CMD ["python", "-m", "sre_agent.serve"]
