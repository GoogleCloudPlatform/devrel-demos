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

ARG SUBSTRATE_VERSION=v1.1.0

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
  && rm -rf /var/lib/apt/lists/* \
  && ARCH="$(dpkg --print-architecture)" \
  && BIN="kubectl-ate-linux-${ARCH}" \
  && BASE="https://github.com/agent-substrate/substrate/releases/download/${SUBSTRATE_VERSION}" \
  && curl -fsSL "${BASE}/${BIN}" -o "/tmp/${BIN}" \
  && curl -fsSL "${BASE}/${BIN}.sha256" -o "/tmp/${BIN}.sha256" \
  && (cd /tmp && sha256sum -c "${BIN}.sha256") \
  && install -m 0755 "/tmp/${BIN}" /usr/local/bin/kubectl-ate \
  && rm -f "/tmp/${BIN}" "/tmp/${BIN}.sha256"

WORKDIR /app
COPY gateway.py dashboard.html ./

ENV PYTHONUNBUFFERED=1
ENV PORT=8080
EXPOSE 8080
CMD ["python", "gateway.py"]
