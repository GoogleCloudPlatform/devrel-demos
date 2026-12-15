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

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

mkdir -p "${DEMO_DIR}/dist"
rm -f "${DEMO_DIR}/dist/sev1-sla-triage.zip"
(cd "${DEMO_DIR}/skills/sev1-sla-triage" && zip -r "${DEMO_DIR}/dist/sev1-sla-triage.zip" . -x "*.DS_Store" "*__pycache__/*" "*.pyc")

SIZE_BYTES=$(wc -c <"${DEMO_DIR}/dist/sev1-sla-triage.zip")
if [ "${SIZE_BYTES}" -gt 512000 ]; then
	echo "ERROR: dist/sev1-sla-triage.zip (${SIZE_BYTES} bytes) exceeds the 500 KiB GAC limit." >&2
	exit 1
fi
echo "Packaged dist/sev1-sla-triage.zip (${SIZE_BYTES} bytes) — ready for GAC upload."
