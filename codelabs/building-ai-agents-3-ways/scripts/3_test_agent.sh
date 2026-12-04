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

# Step 3 (Way 1): Run a live order lookup and a live Model Armor jailbreak test.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# shellcheck source=/dev/null
source "${HOME}/cymbal_env.sh"

export UV_PROJECT_ENVIRONMENT="${HOME}/.venvs/cymbal-refund-agent"
(cd "${REPO_ROOT}" && uv run python scripts/test_agent.py)

echo "View traces in Cloud Console:"
echo "  https://console.cloud.google.com/agent-platform/runtimes?project=${PROJECT_ID}"
echo "View your agent in Agent Registry:"
echo "  https://console.cloud.google.com/agent-platform/agent-registry/agents?project=${PROJECT_ID}"
