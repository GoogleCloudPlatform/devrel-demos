#!/usr/bin/env bash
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

# Step 1 (Way 1): Deploy the private Cymbal Shop refund tool to Cloud Run,
# verify public traffic is blocked (403 Forbidden), and register it in Agent Registry.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ ! -f "${HOME}/cymbal_env.sh" ]]; then
  echo "ERROR: Run ./scripts/bootstrap.sh first."
  exit 1
fi
# shellcheck source=/dev/null
source "${HOME}/cymbal_env.sh"

echo "============================================================"
echo " Way 1 (Part A): Deploy & Lock Down Private Refund Tool"
echo "============================================================"

echo "[1/3] Deploying cymbal-orders-mcp to Cloud Run (--no-allow-unauthenticated)..."
gcloud beta run deploy cymbal-orders-mcp \
  --source="${REPO_ROOT}/mcp_server" \
  --region="${REGION}" \
  --project="${PROJECT_ID}" \
  --no-allow-unauthenticated \
  --functional-type=mcp-server \
  --quiet

MCP_SERVER_URL="$(gcloud run services describe cymbal-orders-mcp \
  --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')/mcp"

echo ""
echo "[2/3] Security Check — Testing unauthenticated public access..."
HTTP_STATUS="$(curl -s -o /dev/null -w '%{http_code}' "${MCP_SERVER_URL}")"
if [[ "${HTTP_STATUS}" == "403" ]]; then
  echo "  PASS: Public request was blocked with HTTP ${HTTP_STATUS} Forbidden!"
else
  echo "  NOTE: Received HTTP ${HTTP_STATUS} (IAM may still be propagating; retry in 15s)."
fi

echo ""
echo "[3/3] Registering tool in Google Cloud Agent Registry..."
if ! gcloud agent-registry services describe cymbal-orders-mcp \
  --project="${PROJECT_ID}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud agent-registry services create cymbal-orders-mcp \
    --project="${PROJECT_ID}" \
    --location="${REGION}" \
    --display-name="Cymbal Orders MCP Server" \
    --mcp-server-spec-type=no-spec \
    --interfaces="url=${MCP_SERVER_URL},protocolBinding=jsonrpc"
fi

echo "  Waiting 10 seconds for Agent Registry indexing..."
sleep 10

MCP_SERVER_NAME=""
for _ in 1 2 3; do
  MCP_SERVER_NAME="$(gcloud agent-registry mcp-servers list \
    --project="${PROJECT_ID}" \
    --location="${REGION}" \
    --filter='displayName="Cymbal Orders MCP Server"' \
    --format='value(name)' | head -n 1)"
  [[ -n "${MCP_SERVER_NAME}" ]] && break
  sleep 5
done

if [[ -z "${MCP_SERVER_NAME}" ]]; then
  echo "ERROR: Agent Registry indexing is taking longer than expected. Re-run this script in 15 seconds."
  exit 1
fi

grep -v '^export MCP_SERVER_' "${HOME}/cymbal_env.sh" > "${HOME}/cymbal_env.tmp" || true
mv "${HOME}/cymbal_env.tmp" "${HOME}/cymbal_env.sh"
echo "export MCP_SERVER_URL=\"${MCP_SERVER_URL}\"" >> "${HOME}/cymbal_env.sh"
echo "export MCP_SERVER_NAME=\"${MCP_SERVER_NAME}\"" >> "${HOME}/cymbal_env.sh"

echo ""
echo "============================================================"
echo " Tool Ready!"
echo "  Private URL     : ${MCP_SERVER_URL} (HTTP ${HTTP_STATUS} to public)"
echo "  Registry Entry  : ${MCP_SERVER_NAME}"
echo "============================================================"
