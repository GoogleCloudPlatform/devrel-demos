#!/usr/bin/env bash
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

# Run a command and keep a redacted copy of its output in out/ (gitignored):
# out/NAME.log is overwritten by each run; out/history/ keeps every run.
# Redaction removes access tokens, API keys and personal email addresses;
# service account emails stay, because they help when debugging IAM, and so do
# the database user names Cloud SQL gives service accounts (NAME@PROJECT.iam).
# Usage: tools/run_logged.sh NAME CMD [ARGS...]
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
name="$1"
shift
mkdir -p "$ROOT/out/history"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
log="$ROOT/out/history/$name-$stamp.log"

redact() {
  sed -u -E \
    -e 's/ya29\.[A-Za-z0-9._-]+/<token>/g' \
    -e 's/AIza[0-9A-Za-z_-]{30,}/<api-key>/g' \
    -e 's/("?(access_token|id_token|refresh_token)"?[:=] *"?)[^", ]+/\1<token>/g' \
    -e 's/([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]*gserviceaccount\.com)/\1#AT#\2/g' \
    -e 's/([A-Za-z0-9._%+-]+)@([a-z0-9-]+\.iam)([^A-Za-z0-9.-]|$)/\1#AT#\2\3/g' \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/<email>/g' \
    -e 's/#AT#/@/g'
}

{
  printf '# %s\n# %s\n' "$stamp" "$*"
  "$@" 2>&1
  printf '# exit %s\n' "$?"
} | redact | tee "$log"
status="$(tail -n1 "$log" | sed -n 's/^# exit //p')"
cp "$log" "$ROOT/out/$name.log"
exit "${status:-1}"
